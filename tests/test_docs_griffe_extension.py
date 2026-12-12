"""The API reference site's Griffe extension, scripts/docs_griffe_extension.py.

Griffe reads the SDK the way the site's build does, statically and with the extension, and
these tests check what the site would show: blocking signatures for the blocking classes,
taken from the stub by full path, deprecation labels, pydantic field descriptions, a
models page that lists exactly the models the SDK's methods take and return, and no
docstring that the site would render wrongly without a warning the docs build gate sees.
"""

import re
from collections.abc import Iterator
from pathlib import Path

import griffe
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
EXTENSION = REPO_ROOT / "scripts" / "docs_griffe_extension.py"
MODELS_PAGE = REPO_ROOT / "docs" / "reference" / "models.md"


@pytest.fixture(scope="module")
def permit_package() -> griffe.Module:
    """The permit package as the site's build reads it."""
    package = griffe.load(
        "permit",
        search_paths=[REPO_ROOT],
        extensions=griffe.load_extensions(str(EXTENSION)),
        docstring_parser="google",
        allow_inspection=False,
    )
    assert isinstance(package, griffe.Module)
    return package


def walk_modules(module: griffe.Module) -> Iterator[griffe.Module]:
    yield module
    for submodule in module.modules.values():
        yield from walk_modules(submodule)


def test_blocking_rest_api_classes_are_the_stub_classes(permit_package: griffe.Module) -> None:
    module = permit_package["api.sync_api_client"]
    blocking = [name for name in module.members if name.startswith("Sync") and "Api" in name]
    assert "SyncRolesApi" in blocking
    assert "SyncPermitApiClient" in blocking

    for name in blocking:
        member = module.members[name]
        if name == "SyncPermitApiClient":
            assert not member.is_alias
            continue
        assert member.is_alias, name
        assert member.final_target.path == f"permit._sync_types.{name}"

    roles_list = module["SyncRolesApi"].members["list"]
    assert "async" not in roles_list.labels
    # The stub qualifies the builtin, which the class's own `list` method would hide. The site
    # shows `list[RoleRead]`: mkdocstrings' default annotations_path, "brief", renders the
    # last part of a dotted name.
    assert str(roles_list.returns) == "builtins.list[RoleRead]"


def test_the_async_client_methods_are_labelled_async(permit_package: griffe.Module) -> None:
    assert "async" in permit_package["api.roles.RolesApi.list"].labels
    assert "async" in permit_package["permit.Permit.check"].labels
    assert "async" not in permit_package["sync.Permit.check"].labels


def test_pdp_role_assignments_are_matched_by_full_path_not_by_name(
    permit_package: griffe.Module,
) -> None:
    # permit.pdp_api and permit.api both have a SyncRoleAssignmentsApi. Matched by name,
    # the PDP one would show the REST API's methods.
    pdp = permit_package["pdp_api.pdp_api_client.SyncRoleAssignmentsApi"]
    rest = permit_package["api.sync_api_client.SyncRoleAssignmentsApi"]

    assert pdp.final_target.path == "permit._sync_types.SyncPdpRoleAssignmentsApi"
    assert rest.final_target.path == "permit._sync_types.SyncRoleAssignmentsApi"
    assert set(pdp.members) == {"list"}
    assert {"assign", "unassign", "bulk_assign"} <= set(rest.members)
    pdp_list = [parameter.name for parameter in pdp.members["list"].parameters]
    assert "resource_instance_key" in pdp_list
    assert "async" not in pdp.members["list"].labels


def test_no_class_made_blocking_at_runtime_is_documented(permit_package: griffe.Module) -> None:
    """A class with the SyncClass metaclass has async methods in the source."""
    runtime_blocking = [
        cls.path
        for module in walk_modules(permit_package)
        for cls in module.classes.values()
        if not cls.is_alias and "metaclass" in cls.keywords
    ]
    assert runtime_blocking == []


def test_names_bound_in_both_branches_show_the_type_checking_one(
    permit_package: griffe.Module,
) -> None:
    assert str(permit_package["enforcement.enforcer.User"].value) == "dict[str, Any] | str"
    model_input = permit_package["utils.model_input.ModelInput"]
    assert model_input.is_attribute
    assert str(model_input.value) == "_Model | dict[str, Any]"
    # A runtime import is left alone: the models import pydantic per major, and bind
    # `EmailStr = str` under `if _typing.TYPE_CHECKING:`.
    assert permit_package["api.models.EmailStr"].target_path == "pydantic.v1.EmailStr"


@pytest.mark.parametrize(
    ("branches", "documented"),
    [
        (("if TYPE_CHECKING:", "    Value = int", "else:", "    class Value: ..."), "int"),
        (("if _typing.TYPE_CHECKING:", "    Value = int", "else:", "    class Value: ..."), "int"),
        (
            (
                "if TYPE_CHECKING:",
                "    Value = int",
                "elif sys.version_info < (3, 11):",
                "    class Value: ...",
                "else:",
                "    class Value: ...",
            ),
            "int",
        ),
        # A runtime import stays.
        (
            (
                "if TYPE_CHECKING:",
                "    Value = int",
                "else:",
                "    from json import JSONDecoder as Value",
            ),
            "json.JSONDecoder",
        ),
        # What the runtime branch imports is not the type checker's binding.
        (
            (
                "if TYPE_CHECKING:",
                "    from json import JSONDecoder as Value",
                "else:",
                "    from json import JSONEncoder as Value",
                "    class Value: ...",
            ),
            "json.JSONDecoder",
        ),
        # The `if` branch of `if not TYPE_CHECKING:` is the runtime's.
        (("if not TYPE_CHECKING:", "    Value = int", "else:", "    class Value: ..."), None),
    ],
    ids=["TYPE_CHECKING", "_typing.TYPE_CHECKING", "elif", "runtime import", "else import", "not"],
)
def test_the_type_checking_branch_binding_is_documented(
    branches: tuple[str, ...], documented: str | None
) -> None:
    imports = ("import sys", "import typing as _typing", "from typing import TYPE_CHECKING")
    package = {"__init__.py": "", "api.py": "\n".join((*imports, *branches, ""))}
    extensions = griffe.load_extensions(str(EXTENSION))
    with griffe.temporary_visited_package("bindings", package, extensions=extensions) as module:
        value = module["api"].members["Value"]
        if documented is None:
            assert not value.is_alias
            assert value.is_class
        else:
            assert value.target_path == documented


@pytest.mark.parametrize("path", ["permit.Permit.wait_for_sync", "sync.Permit.wait_for_sync"])
def test_a_context_manager_returns_what_type_checkers_see(
    permit_package: griffe.Module, path: str
) -> None:
    # The source annotates the generator, Generator[Self, None, None]; type checkers see
    # contextlib._GeneratorContextManager[Self, None, None], whose public base this is.
    method = permit_package[path]
    assert str(method.returns) == "AbstractContextManager[Self]"
    assert method.returns.canonical_path == "contextlib.AbstractContextManager"
    # The Yields section still names what the generator yields.
    yields = next(
        section
        for section in method.docstring.parsed
        if section.kind is griffe.DocstringSectionKind.yields
    )
    assert [str(item.annotation) for item in yields.value] == ["Self"]


@pytest.mark.parametrize(
    ("annotation", "shown"),
    [
        ("Iterator[int]", "AbstractContextManager[int]"),
        ("Generator[str, None, None]", "AbstractContextManager[str]"),
    ],
)
def test_a_context_manager_shows_the_type_it_yields(annotation: str, shown: str) -> None:
    package = {
        "__init__.py": "",
        "api.py": (
            "from collections.abc import Generator, Iterator\n"
            "from contextlib import contextmanager\n"
            "@contextmanager\n"
            f"def session() -> {annotation}:\n"
            "    yield 1\n"
        ),
    }
    extensions = griffe.load_extensions(str(EXTENSION))
    with griffe.temporary_visited_package("contexts", package, extensions=extensions) as module:
        assert str(module["api.session"].returns) == shown


def test_a_context_manager_it_cannot_read_fails_the_load() -> None:
    package = {
        "__init__.py": "",
        "api.py": (
            "from contextlib import contextmanager\n@contextmanager\ndef session():\n    yield\n"
        ),
    }
    extensions = griffe.load_extensions(str(EXTENSION))
    with (
        pytest.raises(ValueError, match=r"Cannot read what contexts\.api\.session yields"),
        griffe.temporary_visited_package("contexts", package, extensions=extensions),
    ):
        pass


# A deprecated async method, and the blocking class that a stub types, the way the SDK lays
# out its blocking clients.
DEPRECATION = "Api.old() is deprecated and will be removed in permit 5.0; use Api.new() instead."
DEPRECATED_PACKAGE = {
    "__init__.py": "",
    "api.py": (
        "from permit.utils.deprecation import deprecated\n"
        "class Api:\n"
        f"    @deprecated({DEPRECATION!r})\n"
        "    async def old(self) -> None:\n"
        '        """Old."""\n'
        "    async def new(self) -> None:\n"
        '        """New."""\n'
    ),
    "stubs.py": (
        "class SyncApi:\n"
        "    def old(self) -> None:\n"
        '        """Old."""\n'
        "    def new(self) -> None:\n"
        '        """New."""\n'
    ),
    "sync.py": (
        "from typing import TYPE_CHECKING\n"
        "from deprecations.api import Api\n"
        "if TYPE_CHECKING:\n"
        "    from deprecations.stubs import SyncApi as SyncApi\n"
        "else:\n"
        "    class SyncApi(Api):\n"
        "        pass\n"
    ),
}


@pytest.mark.parametrize("path", ["api.Api", "sync.SyncApi"], ids=["async", "stub"])
def test_deprecations_are_labelled_with_their_message(path: str) -> None:
    extensions = griffe.load_extensions(str(EXTENSION))
    with griffe.temporary_visited_package(
        "deprecations", DEPRECATED_PACKAGE, extensions=extensions, docstring_parser="google"
    ) as package:
        methods = package[path].members

        assert "deprecated" in methods["old"].labels
        notice = methods["old"].docstring.parsed[-1]
        assert notice.kind is griffe.DocstringSectionKind.admonition
        assert notice.title == "Deprecated"
        assert notice.value.contents == DEPRECATION
        assert "deprecated" not in methods["new"].labels
        assert [section.kind for section in methods["new"].docstring.parsed] == [
            griffe.DocstringSectionKind.text
        ]


def test_methods_that_are_not_deprecated_carry_no_label(permit_package: griffe.Module) -> None:
    assert "deprecated" not in permit_package["api.tenants.TenantsApi.create_user"].labels
    stub = permit_package["api.sync_api_client.SyncTenantsApi"]
    assert "deprecated" not in stub.members["create_user"].labels


def test_pydantic_fields_are_documented_from_their_field_call(
    permit_package: griffe.Module,
) -> None:
    role = permit_package["api.models.RoleRead"]

    name = role.members["name"]
    assert name.docstring.value == "The name of the role"
    assert name.value is None  # required: Field(...)

    description = role.members["description"]
    assert str(description.value) == "None"
    assert description.docstring.value.startswith("optional description string")

    # The description's own indentation and surrounding newlines are dropped.
    granted_to = role.members["granted_to"].docstring.value
    assert granted_to.startswith("A derived role")
    assert "\n        " not in granted_to

    attributes = permit_package["enforcement.interfaces.TenantDetails.attributes"]
    assert str(attributes.value) == "dict()"
    assert role.members["v1compat_settings"].docstring is None


def public_signature_models(package: griffe.Module) -> set[str]:
    """The permit.api.models names in the signatures of the SDK's public methods."""
    found = set()
    for module in walk_modules(package):
        if module.path == "permit.api.models":
            continue
        for cls in module.classes.values():
            if cls.is_alias:
                continue
            for name, member in cls.members.items():
                if name.startswith("_"):
                    continue
                if isinstance(member, griffe.Function):
                    annotations = [p.annotation for p in member.parameters] + [member.returns]
                elif isinstance(member, griffe.Attribute) and "property" in member.labels:
                    annotations = [member.annotation]
                else:
                    continue
                for annotation in annotations:
                    if not isinstance(annotation, griffe.Expr):
                        continue
                    for part in annotation.iterate(flat=True):
                        if isinstance(part, griffe.ExprName):
                            module_path, _, model = part.canonical_path.rpartition(".")
                            if module_path == "permit.api.models":
                                found.add(model)
    return found


def models_on_page() -> list[str]:
    options = MODELS_PAGE.read_text().split("      members:\n", 1)[1]
    return [
        line.removeprefix("        - ")
        for line in options.splitlines()
        if line.startswith("        - ")
    ]


def test_the_models_page_lists_the_models_of_public_signatures(
    permit_package: griffe.Module,
) -> None:
    listed = models_on_page()
    expected = public_signature_models(permit_package)

    assert "RoleRead" in expected
    assert "UserCreate" in expected
    missing = sorted(expected - set(listed))
    extra = sorted(set(listed) - expected)
    page = MODELS_PAGE.relative_to(REPO_ROOT)
    assert not missing, f"Add these models to the members list in {page}: {missing}"
    assert not extra, f"No public method takes or returns these; remove them: {extra}"
    assert listed == sorted(listed, key=str.lower), "Keep the members list alphabetical."


def test_a_deprecation_message_it_cannot_read_fails_the_load() -> None:
    package = {
        "__init__.py": "",
        "api.py": (
            "from permit.utils.deprecation import deprecated\n"
            "MESSAGE = 'gone'\n"
            "class Api:\n"
            "    @deprecated(MESSAGE)\n"
            "    async def old(self) -> None:\n"
            '        """Old."""\n'
        ),
    }
    extensions = griffe.load_extensions(str(EXTENSION))
    with (
        pytest.raises(ValueError, match="Cannot read the deprecation message 'MESSAGE'"),
        griffe.temporary_visited_package("deprecations", package, extensions=extensions),
    ):
        pass


def test_a_field_description_placeholder_is_put_in_backticks() -> None:
    descriptions = {
        "plain": "The key of the <resource_key:resource_instance_key> (i.e: file:my_file)",
        "quoted": "Name it `<type>:<key>` or ``<id>``",
        "autolink": "See <https://docs.permit.io/> or <support@permit.io>",
        "comparison": "Lower when a < b and b > c",
    }
    fields = "".join(
        f"    {name}: str = Field(..., description={text!r})\n"
        for name, text in descriptions.items()
    )
    package = {
        "__init__.py": "",
        "api.py": f"from pydantic import BaseModel, Field\nclass Model(BaseModel):\n{fields}",
    }
    extensions = griffe.load_extensions(str(EXTENSION))
    with griffe.temporary_visited_package("fields", package, extensions=extensions) as module:
        documented = {
            name: module["api.Model"].members[name].docstring.value for name in descriptions
        }

    assert documented == {
        "plain": "The key of the `<resource_key:resource_instance_key>` (i.e: file:my_file)",
        "quoted": descriptions["quoted"],
        "autolink": descriptions["autolink"],
        "comparison": descriptions["comparison"],
    }


# --- docstrings that the site renders wrongly ---------------------------------------------
#
# None of these makes Griffe or mkdocstrings log a warning, so the docs build gate passes them
# while the site drops or garbles the text. Each check names how to write it instead.

FENCE = re.compile(r"^\s*(?:```|~~~)")
CODE_SPAN = re.compile(r"(`+).+?\1")
# What Python-Markdown passes through as an HTML tag, which the browser hides. URL and email
# autolinks render as links.
HTML_TAG = re.compile(r"<(?!(?:https?|ftp)://|mailto:|[^<>\s]+@)/?[A-Za-z][^<>\n]*>")
REST_ROLE = re.compile(r":[a-z]+(?::[a-z]+)?:`")
BULLET = re.compile(r"^(?P<indent>\s*)[-*+]\s+\S")
# A line Griffe can read as the title of a section or an admonition when the next line is
# indented below it.
SECTION_TITLE = re.compile(r"^\s*\w[\w\s-]*:\s*$")
VALUE_SECTIONS = {griffe.DocstringSectionKind.returns, griffe.DocstringSectionKind.yields}


def indentation(line: str) -> int:
    return len(line) - len(line.lstrip())


def outside_code_blocks(text: str) -> list[str]:
    """The lines of `text`, with each line of a fenced code block, fences included, blank."""
    lines = []
    in_block = False
    for line in text.splitlines():
        if FENCE.match(line):
            in_block = not in_block
            lines.append("")
        else:
            lines.append("" if in_block else line)
    return lines


def markdown_defects(text: str) -> list[str]:
    """What Markdown would render wrongly in a docstring, outside its code."""
    defects: list[str] = []
    previous = ""
    in_list = False
    list_indent = 0
    for line in outside_code_blocks(text):
        prose = CODE_SPAN.sub("", line)
        defects.extend(
            f"{tag!r} renders as an HTML tag, which the browser hides: put it in backticks"
            for tag in HTML_TAG.findall(prose)
        )
        if REST_ROLE.search(line):
            defects.append(f"a reST role shows as written in {line.strip()!r}: use `name`")
        if prose.rstrip().endswith("::"):
            defects.append(
                f"a reST literal block marker shows as written in {line.strip()!r}: "
                "end the line with one colon and fence the block"
            )
        if line.lstrip().startswith(">>>"):
            defects.append(
                f"a doctest line renders as a quote: {line.strip()!r}; "
                "put it in a ```pycon block in an Examples section"
            )
        bullet = BULLET.match(line)
        if bullet:
            indent = len(bullet["indent"])
            opens_a_block = not previous.strip() or bool(
                SECTION_TITLE.match(previous) and indent > indentation(previous)
            )
            if not (opens_a_block or in_list):
                defects.append(
                    f"a list item right below a line of text is joined to it: "
                    f"leave a blank line above {line.strip()!r}"
                )
            in_list = True
            list_indent = indent
        elif line.strip() and (
            indentation(line) < list_indent
            or (not previous.strip() and indentation(line) <= list_indent)
        ):
            in_list = False
        previous = line
    return defects


def section_defects(docstring: griffe.Docstring) -> list[str]:
    """What the site would render wrongly in a docstring's Google-style sections."""
    defects: list[str] = []
    for section in docstring.parsed:
        if section.kind in VALUE_SECTIONS:
            title = section.kind.value.capitalize()
            if len(section.value) > 1:
                defects.append(
                    f"the {title} section reads as {len(section.value)} values, one per line "
                    "that starts at its indentation: indent the continuation lines"
                )
            defects.extend(
                f"a {title} item shows {item.name!r} in the name column: "
                f"drop the {item.name + ':'!r} prefix; the type comes from the annotation"
                for item in section.value
                if item.name
            )
        elif section.kind is griffe.DocstringSectionKind.examples and any(
            kind is griffe.DocstringSectionKind.text and any(outside_code_blocks(text))
            for kind, text in section.value
        ):
            defects.append(
                "the Examples section has lines outside a fenced code block, which render "
                "as Markdown: fence them"
            )
    return defects


def docstring_defects(docstring: griffe.Docstring) -> list[str]:
    return markdown_defects(docstring.value) + section_defects(docstring)


def documented_objects(obj: griffe.Object) -> Iterator[griffe.Object]:
    """`obj` and every object it defines, recursively. An alias is documented where it points."""
    yield obj
    for member in obj.members.values():
        if not isinstance(member, griffe.Alias):
            yield from documented_objects(member)


def test_no_docstring_renders_wrongly_on_the_site(permit_package: griffe.Module) -> None:
    scanned = {}
    for obj in documented_objects(permit_package):
        if obj.docstring is not None:
            scanned[obj.path] = docstring_defects(obj.docstring)

    # The blocking client's docstrings are the stub's, and the models' are their fields'
    # descriptions, which the extension makes docstrings.
    assert "permit._sync_types.SyncElementsApi.login_as" in scanned
    assert "permit.api.models.GroupRead.group_instance_key" in scanned
    found = [f"{path}: {defect}" for path, defects in scanned.items() for defect in defects]
    assert found == []


PLANTED_DEFECTS = [
    pytest.param(
        '''"""Grant permissions.

        Args:
            permissions: Permission keys (<resourceKey:actionKey>) to grant.
        """''',
        "'<resourceKey:actionKey>' renders as an HTML tag",
        id="placeholder",
    ),
    pytest.param(
        '''"""Made by :func:`grant`."""''',
        "a reST role shows as written",
        id="reST role",
    ),
    pytest.param(
        '''"""Use it as a context manager::

            with grant():
                pass
        """''',
        "a reST literal block marker",
        id="reST literal block",
    ),
    pytest.param(
        '''"""Grant permissions.

        >>> grant()
        True
        """''',
        "a doctest line renders as a quote",
        id="bare doctest",
    ),
    pytest.param(
        '''"""Grant permissions to the:
        - user
        - tenant
        """''',
        "a list item right below a line of text is joined to it",
        id="list after text",
    ),
    pytest.param(
        '''"""Grant permissions.

        Args:
            permissions: The keys to grant, one of:
                - read
                - write
        """''',
        "a list item right below a line of text is joined to it",
        id="list after an argument's text",
    ),
    pytest.param(
        '''"""Grant permissions.

        Returns:
            bool: Whether they were granted.
        """''',
        "a Returns item shows 'bool' in the name column",
        id="Returns type prefix",
    ),
    pytest.param(
        '''"""Grant permissions.

        Returns:
            Whether they were granted, which is False
            when the role does not exist.
        """''',
        "the Returns section reads as 2 values",
        id="Returns continuation line",
    ),
    pytest.param(
        '''"""Grant permissions.

        Examples:
            # grant read
            grant("read")
        """''',
        "the Examples section has lines outside a fenced code block",
        id="unfenced example",
    ),
]


@pytest.mark.parametrize(("docstring", "defect"), PLANTED_DEFECTS)
def test_each_kind_of_docstring_defect_is_found(docstring: str, defect: str) -> None:
    package = {"__init__.py": "", "api.py": f"def grant() -> bool:\n    {docstring}\n"}
    with griffe.temporary_visited_package("planted", package, docstring_parser="google") as module:
        found = docstring_defects(module["api.grant"].docstring)

    assert len(found) == 1, found
    assert found[0].startswith(defect), found


def test_docstrings_written_as_the_site_renders_them_have_no_defect() -> None:
    docstring = '''"""Grant permissions to the:

        - user, or the user's
          key
        - tenant
        in which they apply.

        Pass keys as `<resource>:<key>` or ``"<type>:<key>"``. See <https://docs.permit.io/>.

        Args:
            permissions: The keys to grant, one of:

                - read
                - write

        Returns:
            Whether they were granted: False when the role does not exist, and an error
                when the API refuses.

        Note:
            - It runs once.

        Examples:
            ```pycon
            >>> grant(["read"])
            True

            ```
        """'''
    package = {"__init__.py": "", "api.py": f"def grant() -> bool:\n    {docstring}\n"}
    with griffe.temporary_visited_package("planted", package, docstring_parser="google") as module:
        assert docstring_defects(module["api.grant"].docstring) == []
