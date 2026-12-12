#!/usr/bin/env python3
"""Find what a permit 3.x -> 4.0.0 upgrade touches in a project.

Read-only and standard library only, so it runs on Python 3.8 and later. It
walks the project's Python files with `ast`, plus its dependency, CI and
type-checker configuration, and prints one line per affected site:

    path:line: ID SAFE|NEEDS-REVIEW message

ID is a change ID from references/changes.md. SAFE marks an edit that can be
applied as described; NEEDS-REVIEW marks a site where the right edit depends on
something static analysis cannot see.

Usage:
    python scan.py [PROJECT_DIR] [--json]

Exit status: 0 whatever is found, 2 on a usage error.
"""

import argparse
import ast
import importlib.util
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Dict, Iterator, List, NamedTuple, Optional, Set, Tuple, Union

SAFE = "SAFE"
REVIEW = "NEEDS-REVIEW"

# What a name holds, when it is traced to a permit client.
ASYNC = "async"
SYNC = "sync"
EITHER = "either"  # a permit client: the async one in one place, the blocking one in another
MAYBE = "maybe"  # a permit client in one place, something else in another
CLIENTS = (ASYNC, SYNC, EITHER)

TITLES = {
    "U1": "The permit requirement",
    "V1": "Python 3.11 or later",
    "V2": "pydantic 2.10 or later",
    "V3": "Higher dependency floors",
    "R1": "The flat permit.api methods are removed",
    "R2": "PermitException is removed",
    "R3": "tenants.add_user() is removed",
    "R4": "resource_instances.list() no longer takes detailed_key",
    "R5": "The json log setting is removed",
    "R6": "The old model names are removed",
    "R7": "Other names no longer importable",
    "M1": "The v1 model methods are deprecated",
    "M2": "Subclasses are pydantic 2 models",
    "M3": "Invalid input raises pydantic.ValidationError",
    "M8": "Email configurations are root models",
}

# Removed flat method -> (replacement, relative to the client; keyword renames).
# A None rename map means the three arguments become one assignment argument.
FLAT_METHODS: Dict[str, Tuple[str, Optional[Dict[str, str]]]] = {
    "get_user": ("api.users.get", {}),
    "get_role": ("api.roles.get", {}),
    "get_tenant": ("api.tenants.get", {}),
    "get_assigned_roles": (
        "api.users.get_assigned_roles",
        {"user_key": "user", "tenant_key": "tenant"},
    ),
    "get_resource": ("api.resources.get", {}),
    "list_roles": ("api.roles.list", {}),
    "sync_user": ("api.users.sync", {}),
    "delete_user": ("api.users.delete", {}),
    "list_tenants": ("api.tenants.list", {}),
    "create_tenant": ("api.tenants.create", {"tenant": "tenant_data"}),
    "update_tenant": ("api.tenants.update", {"tenant": "tenant_data"}),
    "delete_tenant": ("api.tenants.delete", {}),
    "create_role": ("api.roles.create", {"role": "role_data"}),
    "update_role": ("api.roles.update", {"role": "role_data"}),
    "assign_role": ("api.users.assign_role", None),
    "unassign_role": ("api.users.unassign_role", None),
    "delete_role": ("api.roles.delete", {}),
    "create_resource": ("api.resources.create", {"resource": "resource_data"}),
    "update_resource": ("api.resources.update", {"resource": "resource_data"}),
    "delete_resource": ("api.resources.delete", {}),
    "elements_login_as": ("elements.login_as", {}),
}
ASSIGNMENT_KEYS = {"user_key": "user", "role_key": "role", "tenant_key": "tenant"}

# Modules whose import aliases the scan follows: permit, and pydantic for pydantic.v1 (M3).
TRACED_MODULES = {"permit", "pydantic"}

ASYNC_CLIENTS = {"permit.Permit", "permit.permit.Permit"}
SYNC_CLIENTS = {"permit.sync.Permit"}
CONFIG_CLASSES = {"permit.PermitConfig", "permit.config.PermitConfig"}
LOGGER_CONFIG_CLASSES = {"permit.config.LoggerConfig"}
MODEL_MODULES = {"permit", "permit.api.models"}
V1_VALIDATION_ERRORS = {
    "pydantic.v1.ValidationError",
    "pydantic.v1.error_wrappers.ValidationError",
}
PARSE_OBJ_AS = {
    "pydantic.v1.parse_obj_as",
    "pydantic.v1.tools.parse_obj_as",
    "pydantic.parse_obj_as",
}
ROOT_MODELS = {"EmailConfigurationCreate", "EmailConfigurationRead"}
# pydantic v1's validators, and what each does in a subclass of an SDK model.
_REFUSED = "defining the class raises TypeError, as permit 4 refuses pydantic.v1's validators: "
_DEPRECATED = "pydantic 2 warns that it is deprecated: "
V1_VALIDATORS = {
    "pydantic.v1.validator": _REFUSED + "use @field_validator",
    "pydantic.v1.root_validator": _REFUSED + "use @model_validator",
    "pydantic.validator": _DEPRECATED + "use @field_validator",
    "pydantic.root_validator": _DEPRECATED
    + "use @model_validator (without pre=True or skip_on_failure=True, defining the class "
    "raises PydanticUserError)",
}
V1_FIELDS = {"pydantic.v1.Field", "pydantic.v1.fields.Field"}
V1_BASE_CONFIGS = {
    "pydantic.v1.BaseConfig",
    "pydantic.v1.config.BaseConfig",
    "pydantic.v1.main.BaseConfig",
}
# The capitalised names permit exports, or 3.x exported, that are not SDK models, such as User, a
# dict or a str, and Context, a dict. Every other capitalised name from permit is a model class.
# test_migration_skill_4.py checks this list against the SDK.
NOT_MODELS = frozenset(
    {
        # Type aliases, the clients, the exceptions and the API classes.
        "Action",
        "Context",
        "Resource",
        "User",
        "Permit",
        "PermitAlreadyExistsError",
        "PermitApiDetailedError",
        "PermitApiError",
        "PermitConnectionError",
        "PermitContextChangeError",
        "PermitContextError",
        "PermitError",
        "PermitException",
        "PermitNotFoundError",
        "PermitValidationError",
        "BasePermitApi",
        "DeprecatedApi",
        "ElementsApi",
        "ResourcesApi",
        "RolesApi",
        "SyncDeprecatedApi",
        "TenantsApi",
        "UsersApi",
        # What permit imports from typing, uuid, enum and pydantic, and the names 4.0 removed.
        "Any",
        "Dict",
        "List",
        "Literal",
        "Optional",
        "Union",
        "UUID",
        "Enum",
        "AnyUrl",
        "BaseModel",
        "ConfigDict",
        "EmailStr",
        "Extra",
        "Field",
        "RootModel",
        "PERMIT_MODULE",
        "PYDANTIC_VERSION",
        "TData",
        # The API schema's enums.
        "APIKeyOwnerType",
        "AttributeType",
        "AuditLogQueryType",
        "AuditLogSortKey",
        "AuthMechanism",
        "BillingTierType",
        "ConditionSetType",
        "ElementsPermissionLevel",
        "ElementsType",
        "EmailMessageKeys",
        "EmailTemplateType",
        "Engine",
        "EnvironmentCopyConflictStrategy",
        "ErrorCode",
        "HttpMethods",
        "InviteStatus",
        "MemberAccessLevel",
        "MemberAccessObj",
        "Methods",
        "MissingUserPolicy",
        "OnboardingStep",
        "PolicyRepoStatus",
        "RequestStatus",
        "RequestType",
        "SearchOperator",
        "TaskStatus",
        "UserInviteStatus",
        "UserStatus",
        "WebhookType",
    }
)

_OPAL_NAMES = (
    "ConditionSetData",
    "ResourceInstanceAttributeData",
    "RoleData",
    "TenantData",
    "UserData",
)
_PYDANTIC_NAME = (
    "R7",
    REVIEW,
    (
        "it was pydantic.v1's (pydantic's own on pydantic 1): import it from pydantic.v1 to keep "
        "your models as they are, or from pydantic to make them pydantic 2 models"
    ),
)
_NOW_PYDANTIC_2 = (
    "R7",
    REVIEW,
    (
        "it is still importable here, but it is pydantic 2's now, not pydantic.v1's: import it "
        "from pydantic (or pydantic.v1 for your pydantic v1 models)"
    ),
)
_VERSION_FIX = (
    "R7",
    REVIEW,
    (
        "read pydantic.VERSION, a string; PYDANTIC_VERSION was a tuple of ints parsed from it. "
        "permit 4 always runs on pydantic 2, so a branch for pydantic 1 can go"
    ),
)
_EXCEPTION_FIX = (
    "R2",
    SAFE,
    (
        "catch PermitConnectionError, the only exception the SDK raised that was one; "
        "PermitError also catches API, not-found, validation and context errors"
    ),
)
EXCEPTION_NAMES = {"permit.PermitException", "permit.exceptions.PermitException"}
# Where a use of PermitException is the project's own exception, not a catch of the SDK's.
_OWN_EXCEPTION_FIX = (
    "it does not exist in permit 4, and this code does more than catch it: it raises, builds, "
    "subclasses or passes it on. PermitConnectionError is no drop-in here: it takes one message "
    "argument, and a handler that retries on a connection error would retry this one too. Derive "
    "the project's exception from PermitError, as 3.x's PermitException did, and catch it by its "
    "own name, or PermitError, where the project caught PermitException: except "
    "PermitConnectionError does not catch it"
)
# Calls that test for an exception class, and which argument holds the class.
CATCHING_CALLS = {
    "isinstance": 1,
    "issubclass": 1,
    "raises": 0,
    "assertRaises": 0,
    "assertRaisesRegex": 0,
}
_DEPRECATION_FIX = (
    "R7",
    REVIEW,
    (
        "use typing_extensions.deprecated, or warnings.deprecated on Python 3.13 and later, "
        "which type checkers also read"
    ),
)
_ACCESS_REQUESTS_FIX = (
    "R6",
    REVIEW,
    (
        "use PaginatedResultAccessRequestList, whose items are AccessRequestList, not "
        "AccessRequestRead"
    ),
)
REMOVED: Dict[Tuple[str, str], Tuple[str, str, str]] = {
    ("permit", "PermitException"): _EXCEPTION_FIX,
    ("permit.exceptions", "PermitException"): _EXCEPTION_FIX,
    ("permit", "PaginatedResultAccessRequestRead"): _ACCESS_REQUESTS_FIX,
    ("permit.api.models", "PaginatedResultAccessRequestRead"): _ACCESS_REQUESTS_FIX,
    ("permit.utils.pydantic_version", "PYDANTIC_VERSION"): _VERSION_FIX,
    ("permit.utils", "pydantic_version"): _VERSION_FIX,
    ("permit.api.sync_api_client", "SyncDeprecatedApi"): (
        "R7",
        REVIEW,
        "it went with the flat methods (R1), and has no replacement",
    ),
    ("permit.utils.deprecation", "deprecated"): _DEPRECATION_FIX,
    ("permit.utils", "deprecation"): _DEPRECATION_FIX,
    ("permit.api.base", "TData"): (
        "R7",
        REVIEW,
        'define your own TypeVar, such as TypeVar("TData", bound=pydantic.BaseModel)',
    ),
    ("permit.logger", "PERMIT_MODULE"): ("R7", SAFE, 'use the string "permit", the value it held'),
    ("permit", "BaseModel"): _PYDANTIC_NAME,
    ("permit", "Extra"): _PYDANTIC_NAME,
    ("permit.api.models", "BaseModel"): _PYDANTIC_NAME,
    ("permit.api.models", "Extra"): _PYDANTIC_NAME,
}
for _prefix in ("DataGeneratorLibSchemasSchemaOpalData", "PermitBackendSchemasSchemaOpalData"):
    for _name in _OPAL_NAMES:
        for _module in MODEL_MODULES:
            REMOVED[(_module, _prefix + _name)] = ("R6", SAFE, f"use {_name}, the same class")
REMOVED[("permit.api", "deprecated")] = (
    "R7",
    REVIEW,
    "import each name it held from the module that defines it",
)
# Names permit 4 still exports, which are pydantic 2's now, not pydantic.v1's.
PYDANTIC_2_NAMES: Dict[Tuple[str, str], Tuple[str, str, str]] = {
    (module, name): _NOW_PYDANTIC_2
    for module in MODEL_MODULES
    for name in ("AnyUrl", "EmailStr", "Field", "conint", "constr")
}

# permit.api.deprecated is gone. Each name it imported, and the module that defines it.
DEPRECATED_MODULE = "permit.api.deprecated"
DEPRECATED_MODULE_NAMES = {
    "BasePermitApi": "permit.api.base",
    "ElementsApi": "permit.api.elements",
    "EmbeddedLoginRequestOutput": "permit.api.elements",
    "ResourcesApi": "permit.api.resources",
    "RolesApi": "permit.api.roles",
    "TenantsApi": "permit.api.tenants",
    "UsersApi": "permit.api.users",
    "PermitConfig": "permit",
}
# Modules permit 4 removed -> what to do instead.
REMOVED_MODULES = {
    DEPRECATED_MODULE: "import each name from the module that defines it",
    "permit.utils.deprecation": _DEPRECATION_FIX[2],
    "permit.utils.pydantic_version": _VERSION_FIX[2],
}

# pydantic v1 method -> (pydantic 2 method, keywords the two share; None: any keyword).
V1_METHODS: Dict[str, Tuple[str, Optional[Set[str]]]] = {
    "dict": (
        "model_dump",
        {"include", "exclude", "by_alias", "exclude_unset", "exclude_defaults", "exclude_none"},
    ),
    "json": (
        "model_dump_json",
        {
            "include",
            "exclude",
            "by_alias",
            "exclude_unset",
            "exclude_defaults",
            "exclude_none",
            "indent",
        },
    ),
    "parse_obj": ("model_validate", set()),
    "parse_raw": ("model_validate_json", set()),
    "copy": ("model_copy", {"update", "deep"}),
    "construct": ("model_construct", None),
    "schema": ("model_json_schema", {"by_alias", "ref_template"}),
}
# pydantic v1 attribute -> (pydantic 2 attribute, safety).
V1_ATTRIBUTES = {
    "__fields_set__": ("model_fields_set", SAFE),
    "__fields__": ("model_fields", REVIEW),
}

Version = Tuple[int, ...]
Bound = Tuple[str, Version]

# Allowed version ranges under permit 4.0.0's floors, as [low, high) pairs; None is open.
# permit 4.0.0 raised idna from 3.19 to 3.21, and requires pydantic 2.10.0 (2.12.0 on
# Python 3.14), below 3. The other floors are permit 3.2.0's.
FLOORS: Dict[str, List[Tuple[Optional[Version], Optional[Version]]]] = {
    "aiohttp": [((3, 14, 5), (4,))],
    "dnspython": [((2, 9, 2), (3,))],
    "idna": [((3, 21), (4,))],
    "typing-extensions": [((4, 16, 0), (5,))],
    "loguru": [((0, 8, 0), (1,))],
    "multidict": [((7, 2, 1), (8,))],
    "yarl": [((1, 25, 1), (2,))],
    "pydantic": [((2, 10, 0), (3,))],
}
FLOOR_TEXT = {
    "aiohttp": "aiohttp>=3.14.5,<4",
    "dnspython": "dnspython>=2.9.2,<3",
    "idna": "idna>=3.21,<4",
    "typing-extensions": "typing-extensions>=4.16.0,<5",
    "loguru": "loguru>=0.8.0,<1",
    "multidict": "multidict>=7.2.1,<8",
    "yarl": "yarl>=1.25.1,<2",
    "pydantic": "pydantic>=2.10.0,<3 (>=2.12.0,<3 on Python 3.14)",
}

SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "site-packages",
    "dist-packages",
    "node_modules",
    "__pycache__",
    "build",
    "dist",
    ".tox",
    ".nox",
    ".eggs",
    "__pypackages__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
}
# The migration skills, which a project may keep in .claude/skills: their scanners name permit's
# modules, which a text search would take for the project's own use of them.
MIGRATION_SKILL_RE = re.compile(r"permit-python-\d+-migration")
LOCK_FILES = {"poetry.lock", "uv.lock", "pdm.lock", "Pipfile.lock"}
CI_FILE_NAMES = {".gitlab-ci.yml", ".travis.yml", "azure-pipelines.yml", "bitbucket-pipelines.yml"}


class Finding(NamedTuple):
    """One affected site: where it is, which change it is and whether the edit is SAFE."""

    path: str
    line: int
    change: str
    safety: str
    message: str


def normalize_name(name: str) -> str:
    """The PEP 503 normalized form of a distribution name."""
    return re.sub(r"[-_.]+", "-", name).lower()


QUOTE_LIMIT = 200


def clipped(text: str) -> str:
    """Project text as a finding quotes it: on one line, without backticks, cut to QUOTE_LIMIT.

    An agent acts on the findings, so text from the project can't end a message's quoting, start
    a line of its own or run on.
    """
    text = "".join(char if char.isprintable() else " " for char in text).replace("`", "'").strip()
    return text if len(text) <= QUOTE_LIMIT else text[: QUOTE_LIMIT - 3] + "..."


# ---------------------------------------------------------------------------
# Version specifiers
# ---------------------------------------------------------------------------


def parse_version(text: str) -> Optional[Version]:
    """The leading numeric release of a version string, e.g. (3, 10) for "3.10rc1"."""
    match = re.match(r"\s*v?(\d+(?:\.\d+)*)", text)
    if match is None:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def _padded(left: Version, right: Version) -> Tuple[Version, Version]:
    length = max(len(left), len(right))
    return left + (0,) * (length - len(left)), right + (0,) * (length - len(right))


def compare(left: Version, right: Version) -> int:
    """-1, 0 or 1 as `left` is below, equal to or above `right`; missing parts count as 0."""
    left, right = _padded(left, right)
    return (left > right) - (left < right)


def bump(version: Version, index: int) -> Version:
    """The version with component `index` raised by one and the components after it dropped."""
    index = max(0, min(index, len(version) - 1))
    return (*version[:index], version[index] + 1)


_CLAUSE_RE = re.compile(r"^(===|==|!=|~=|>=|<=|>|<|\^|~)?\s*v?([0-9][0-9A-Za-z.*+!-]*)$")


def clause_bounds(clause: str) -> Optional[List[Bound]]:
    """Turn one specifier clause into bounds. None means the clause is not understood."""
    clause = clause.strip()
    if clause in ("", "*"):
        return []
    match = _CLAUSE_RE.match(clause)
    if match is None:
        return None
    operator = match.group(1) or "=="
    raw = match.group(2)
    version = parse_version(raw)
    if version is None:
        return None
    if operator == "!=":
        return []
    if operator in ("==", "===") and raw.endswith(".*"):
        return [(">=", version), ("<", bump(version, len(version) - 1))]
    if operator in ("==", "==="):
        return [("==", version)]
    if operator == "~=":
        if len(version) < 2:
            return None
        return [(">=", version), ("<", bump(version, len(version) - 2))]
    if operator == "^":
        nonzero = [index for index, part in enumerate(version) if part != 0]
        return [(">=", version), ("<", bump(version, nonzero[0] if nonzero else len(version) - 1))]
    if operator == "~":
        return [(">=", version), ("<", bump(version, 1 if len(version) >= 2 else 0))]
    return [(operator, version)]


def parse_spec(spec: str) -> Optional[List[List[Bound]]]:
    """Parse a PEP 440 or Poetry specifier into alternatives of bounds. None if not understood."""
    alternatives: List[List[Bound]] = []
    for alternative in spec.split("||"):
        bounds: List[Bound] = []
        for part in alternative.split(","):
            for clause in re.split(r"(?<=\S)\s+(?=[<>=!~^])", part.strip()):
                parsed = clause_bounds(clause)
                if parsed is None:
                    return None
                bounds.extend(parsed)
        alternatives.append(bounds)
    return alternatives


def _intersects(bounds: List[Bound], low: Optional[Version], high: Optional[Version]) -> bool:
    lower: Optional[Tuple[Version, bool]] = (low, True) if low is not None else None
    upper: Optional[Tuple[Version, bool]] = (high, False) if high is not None else None
    for operator, version in bounds:
        if operator in (">=", ">", "=="):
            inclusive = operator != ">"
            if lower is None or compare(version, lower[0]) > 0:
                lower = (version, inclusive)
            elif compare(version, lower[0]) == 0:
                lower = (version, lower[1] and inclusive)
        if operator in ("<=", "<", "=="):
            inclusive = operator != "<"
            if upper is None or compare(version, upper[0]) < 0:
                upper = (version, inclusive)
            elif compare(version, upper[0]) == 0:
                upper = (version, upper[1] and inclusive)
    if lower is None or upper is None:
        return True
    order = compare(lower[0], upper[0])
    return order < 0 or (order == 0 and lower[1] and upper[1])


def intersects(
    alternatives: List[List[Bound]], low: Optional[Version], high: Optional[Version]
) -> bool:
    """Whether some version in [low, high) satisfies the parsed specifier."""
    return any(_intersects(bounds, low, high) for bounds in alternatives)


def python_below_311(spec: str) -> bool:
    """Whether the specifier allows a Python older than 3.11."""
    alternatives = parse_spec(spec)
    return alternatives is not None and intersects(alternatives, None, (3, 11))


def minors_below_311(text: str) -> List[str]:
    """Python versions like 3.10 or 3.10.16 in text that are older than 3.11."""
    return [
        match.group(0)
        for match in re.finditer(r"(?<![\w.])3\.(\d+)(?:\.\d+)?(?![\w.])", text)
        if int(match.group(1)) < 11
    ]


# ---------------------------------------------------------------------------
# Dependency and configuration files
# ---------------------------------------------------------------------------


class Requirement(NamedTuple):
    """A declared requirement: where it is, its normalized name, specifier and text."""

    path: str
    line: int
    name: str
    spec: str
    text: str


_REQUIREMENT_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*(.*)$")


def split_requirement(text: str) -> Optional[Tuple[str, str]]:
    """Split a PEP 508 string into (normalized name, specifier). Markers are dropped."""
    text = text.split(";", 1)[0].strip()
    match = _REQUIREMENT_RE.match(text)
    if match is None:
        return None
    rest = match.group(3).strip()
    if rest.startswith("@"):
        return normalize_name(match.group(1)), "@"
    return normalize_name(match.group(1)), rest.strip("()").strip()


class ProjectFacts:
    """What the dependency and configuration files say, gathered before the code is scanned."""

    def __init__(self) -> None:
        self.requirements: List[Requirement] = []
        self.locked_permit: List[Tuple[str, int, str]] = []
        self.python_pins: List[Tuple[str, int, str]] = []
        self.findings: List[Finding] = []

    def add_requirement(self, path: str, line: int, text: str) -> None:
        """Record a requirement found at `path:line`, if it parses."""
        parsed = split_requirement(text)
        if parsed is not None:
            self.requirements.append(Requirement(path, line, parsed[0], parsed[1], clipped(text)))

    def add_python_pin(self, path: str, line: int, text: str, *, below: bool) -> None:
        """Record a Python version pin; one below 3.11 is also a V1 finding."""
        shown = clipped(text)
        self.python_pins.append((path, line, shown))
        if below:
            self.findings.append(
                Finding(
                    path,
                    line,
                    "V1",
                    REVIEW,
                    f"`{shown}` allows or targets Python below 3.11; permit 4 needs 3.11+",
                )
            )

    def add_mypy_plugins(self, path: str, line: int, text: str) -> None:
        """Flag the pydantic.v1.mypy plugin, which the SDK's models no longer need."""
        if re.search(r"\bpydantic\.v1\.mypy\b", text):
            self.findings.append(
                Finding(
                    path,
                    line,
                    "M1",
                    REVIEW,
                    "the SDK's models are pydantic 2 models, which pydantic.mypy checks: drop "
                    "pydantic.v1.mypy unless the project's own code has pydantic.v1 models",
                )
            )


_COMPILED_RE = re.compile(r"#\s*(?:This file (?:is|was) autogenerated by|via\b)")


def requirement_lines(lines: List[str]) -> Iterator[Tuple[int, str]]:
    """(line number, requirement) for each requirement line, without comments or options."""
    for number, raw in enumerate(lines, 1):
        text = re.split(r"\s#", raw, maxsplit=1)[0].strip()
        if text and not text.startswith(("#", "-")):
            yield number, text.rstrip("\\").strip()


_INCLUDE_RE = re.compile(r"^(?:-r|-c|--requirement|--constraint)(?:\s*=\s*|\s*)(\S+)")


def included_files(lines: List[str]) -> List[str]:
    """The files a requirements file includes with -r or -c, as written."""
    found = []
    for raw in lines:
        match = _INCLUDE_RE.match(raw.strip())
        if match:
            found.append(match.group(1))
    return found


def scan_requirements_txt(facts: ProjectFacts, rel: str, lines: List[str]) -> None:
    """Record a requirements file's requirements, or the permit pin of a compiled one."""
    if any(_COMPILED_RE.search(line) for line in lines):
        # pip-compile or `uv pip compile` output is a lock: its pins follow from the requirements it
        # was compiled from, and `httpx==...  # via permit` is not the project declaring httpx.
        for number, text in requirement_lines(lines):
            parsed = split_requirement(text)
            pinned = (
                re.match(r"^===?\s*([^\s,;]+)$", parsed[1])
                if parsed and parsed[0] == "permit"
                else None
            )
            if pinned:
                _locked_permit(facts, rel, number, pinned.group(1), compiled=True)
        return
    for number, text in requirement_lines(lines):
        facts.add_requirement(rel, number, text)


_TABLE_RE = re.compile(r"^\s*\[\[?([^\]]+)\]\]?\s*(#.*)?$")
_KEY_RE = re.compile(r"^\s*([A-Za-z0-9_.\"'-]+)\s*=\s*(.*)$")
_QUOTED_RE = re.compile(r"\"([^\"]*)\"|'([^']*)'")


def _quoted(text: str) -> List[str]:
    return [double or single for double, single in _QUOTED_RE.findall(text)]


def _unquoted(text: str) -> str:
    return _QUOTED_RE.sub("", text)


def _without_comment(line: str) -> str:
    """A TOML line without its comment: the text before the first # outside a string."""
    quote = ""
    escaped = False
    for index, char in enumerate(line):
        if escaped:
            escaped = False
        elif quote == '"' and char == "\\":
            escaped = True
        elif quote:
            quote = "" if char == quote else quote
        elif char in "\"'":
            quote = char
        elif char == "#":
            return line[:index]
    return line


def _requirement_key(table: str, key: str) -> bool:
    if table == "project":
        return key == "dependencies"
    if table in ("project.optional-dependencies", "dependency-groups"):
        return True
    if table == "tool.uv":
        return key in ("dev-dependencies", "constraint-dependencies", "override-dependencies")
    return table.startswith("tool.pdm") and "dependencies" in (table + key)


def _poetry_table(table: str) -> bool:
    return table in ("tool.poetry.dependencies", "tool.poetry.dev-dependencies") or bool(
        re.match(r"tool\.poetry\.group\.[^.]+\.dependencies$", table)
    )


def _table_value_spec(value: str) -> Optional[str]:
    """The version spec of a Poetry or Pipfile entry: "spec" or {version = "spec", ...}."""
    value = value.strip()
    if value.startswith("{"):
        match = re.search(r"version\s*=\s*[\"']([^\"']*)[\"']", value)
        return match.group(1) if match else None
    quoted = _quoted(value)
    return quoted[0] if quoted else None


def scan_toml(facts: ProjectFacts, rel: str, lines: List[str], *, pipfile: bool) -> None:
    """Line-based reading of pyproject.toml and Pipfile: no TOML parser in 3.8's stdlib."""
    table = ""
    array_key: Optional[str] = None

    for number, raw in enumerate(lines, 1):
        text = _without_comment(raw)
        header = _TABLE_RE.match(raw)
        if header and array_key is None:
            table = header.group(1).strip().replace('"', "").replace("'", "")
            continue
        key: Optional[str] = None
        value = text
        if array_key is None:
            key_match = _KEY_RE.match(text)
            if key_match:
                key = key_match.group(1).strip("\"'")
                value = key_match.group(2)
            if key is not None and value.strip().startswith("[") and "]" not in _unquoted(value):
                array_key = key
        current_key = array_key if array_key is not None else key

        if (
            pipfile
            and table in ("packages", "dev-packages")
            and key is not None
            and array_key is None
        ):
            spec = _table_value_spec(value)
            if spec is not None:
                facts.add_requirement(rel, number, f"{key} {'' if spec == '*' else spec}")
        elif not pipfile and _poetry_table(table) and key is not None and array_key is None:
            spec = _table_value_spec(value)
            if key == "python" and spec is not None:
                facts.add_python_pin(
                    rel, number, f'python = "{spec}"', below=python_below_311(spec)
                )
            elif spec is not None:
                facts.add_requirement(rel, number, f"{key} {'' if spec == '*' else spec}")
        elif current_key is not None and _requirement_key(table, current_key):
            for requirement in _quoted(value):
                facts.add_requirement(rel, number, requirement)

        if table == "project" and key == "requires-python":
            for spec in _quoted(value):
                facts.add_python_pin(
                    rel, number, f'requires-python = "{spec}"', below=python_below_311(spec)
                )
        if table == "project" and current_key == "classifiers":
            scan_classifiers(facts, rel, number, text)
        if (pipfile and table == "requires") or table in ("tool.mypy", "tool.pyright"):
            scan_version_setting(facts, rel, number, raw)
        if table == "tool.mypy" and current_key == "plugins":
            facts.add_mypy_plugins(rel, number, text)

        if array_key is not None and "]" in _unquoted(text if key is None else value):
            array_key = None


def scan_classifiers(facts: ProjectFacts, rel: str, number: int, text: str) -> None:
    """Record a `Programming Language :: Python :: 3.x` classifier as a Python pin."""
    match = re.search(r"Programming Language :: Python :: (3\.\d+)", text)
    if match:
        version = match.group(1)
        facts.add_python_pin(rel, number, version, below=bool(minors_below_311(version)))


def scan_version_setting(facts: ProjectFacts, rel: str, number: int, raw: str) -> None:
    """python_version (mypy, Pipfile), pythonVersion (pyright) and python_full_version."""
    match = re.match(
        r"^\s*[\"']?(python_version|pythonVersion|python_full_version)[\"']?"
        r"\s*[:=]\s*[\"']?(\d+\.\d+)",
        raw,
    )
    if match:
        facts.add_python_pin(
            rel, number, raw.strip().rstrip(","), below=bool(minors_below_311(match.group(2)))
        )


def scan_ini(facts: ProjectFacts, rel: str, lines: List[str]) -> None:
    """setup.cfg, tox.ini, mypy.ini and pytest.ini."""
    section = ""
    key: Optional[str] = None
    name = Path(rel).name

    for number, raw in enumerate(lines, 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        header = re.match(r"^\[([^\]]+)\]", stripped)
        if header:
            section = header.group(1).strip()
            key = None
            continue
        continuation = raw[:1] in (" ", "\t")
        if not continuation:
            key_match = re.match(r"^([A-Za-z0-9_.-]+)\s*[=:]\s*(.*)$", stripped)
            key = key_match.group(1) if key_match else None
            value = key_match.group(2) if key_match else ""
        else:
            value = stripped

        requirement_value = (
            section == "options" and key == "install_requires"
        ) or section == "options.extras_require"
        if requirement_value and value:
            facts.add_requirement(rel, number, value)
        if section == "options" and key == "python_requires" and not continuation:
            facts.add_python_pin(rel, number, stripped, below=python_below_311(value))
        if section == "metadata" and key == "classifiers":
            scan_classifiers(facts, rel, number, value)
        if section == "mypy" and not continuation:
            scan_version_setting(facts, rel, number, stripped)
        if section == "mypy" and key == "plugins":
            facts.add_mypy_plugins(rel, number, value)
        if name == "tox.ini":
            tokens = [token for token in re.findall(r"\bpy3(\d{1,2})\b", raw) if int(token) < 11]
            tokens += [minor for minor in re.findall(r"\bpython3\.(\d+)\b", raw) if int(minor) < 11]
            if tokens:
                facts.add_python_pin(rel, number, stripped, below=True)


def scan_setup_py(facts: ProjectFacts, rel: str, tree: ast.AST) -> None:
    """Record setup()'s requirements, python_requires and classifiers."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = (
            func.attr
            if isinstance(func, ast.Attribute)
            else func.id
            if isinstance(func, ast.Name)
            else ""
        )
        if name != "setup":
            continue
        for keyword in node.keywords:
            if keyword.arg in ("install_requires", "tests_require"):
                for element in _string_elements(keyword.value):
                    facts.add_requirement(rel, element.lineno, str(element.value))
            elif keyword.arg == "extras_require" and isinstance(keyword.value, ast.Dict):
                for value in keyword.value.values:
                    for element in _string_elements(value):
                        facts.add_requirement(rel, element.lineno, str(element.value))
            elif keyword.arg == "python_requires" and isinstance(keyword.value, ast.Constant):
                spec = str(keyword.value.value)
                facts.add_python_pin(
                    rel,
                    keyword.value.lineno,
                    f'python_requires="{spec}"',
                    below=python_below_311(spec),
                )
            elif keyword.arg == "classifiers":
                for element in _string_elements(keyword.value):
                    scan_classifiers(facts, rel, element.lineno, str(element.value))


def _string_elements(node: ast.AST) -> List[ast.Constant]:
    if isinstance(node, (ast.List, ast.Tuple)):
        return [
            element
            for element in node.elts
            if isinstance(element, ast.Constant) and isinstance(element.value, str)
        ]
    return []


def scan_lock(facts: ProjectFacts, rel: str, lines: List[str]) -> None:
    """Only the locked permit version: a lock's other pins follow from the requirements."""
    for number, raw in enumerate(lines, 1):
        if re.match(r"^\s*name\s*=\s*\"permit\"\s*$", raw):
            for offset, following in enumerate(lines[number : number + 3], 1):
                match = re.match(r"^\s*version\s*=\s*\"([^\"]+)\"", following)
                if match:
                    _locked_permit(facts, rel, number + offset, match.group(1))
                    break
        if re.match(r"^\s*\"permit\"\s*:\s*\{", raw):
            for offset, following in enumerate(lines[number : number + 12], 1):
                match = re.match(r"^\s*\"version\"\s*:\s*\"==([^\"]+)\"", following)
                if match:
                    _locked_permit(facts, rel, number + offset, match.group(1))
                    break


def _locked_permit(
    facts: ProjectFacts, rel: str, number: int, version_text: str, *, compiled: bool = False
) -> None:
    shown = clipped(version_text)
    facts.locked_permit.append((rel, number, shown))
    version = parse_version(version_text)
    if version is None or compare(version, (4,)) >= 0:
        return
    if compare(version, (3,)) < 0:
        message = (
            f"locks permit {shown}, a 2.x release: upgrade to 3.x first with the "
            "permit-python-3-migration skill, then run this one"
        )
        facts.findings.append(Finding(rel, number, "U1", REVIEW, message))
        return
    if compiled:
        message = (
            f"compiled requirements (a lock) pin permit {shown}: don't edit this file; "
            "raise the requirement it is compiled from, then regenerate it with the command in its "
            "header"
        )
    else:
        message = f"locks permit {shown}; regenerate the lock after raising the requirement"
    facts.findings.append(Finding(rel, number, "U1", SAFE, message))


def scan_python_version_file(facts: ProjectFacts, rel: str, lines: List[str]) -> None:
    """.python-version, runtime.txt and .tool-versions."""
    for number, raw in enumerate(lines, 1):
        stripped = raw.split("#", 1)[0].strip()
        if not stripped:
            continue
        if Path(rel).name == ".tool-versions" and not stripped.startswith("python"):
            continue
        # PyPy's versions name the Python they implement: pypy3.10 is Python 3.10.
        version = re.sub(r"^pypy(?=3\.)", "", stripped)
        if re.search(r"(?<![\w.])3\.\d+", version):
            facts.add_python_pin(rel, number, stripped, below=bool(minors_below_311(version)))


# python:3.10-slim, and uv's images, such as ghcr.io/astral-sh/uv:python3.10-bookworm-slim.
_IMAGE_RE = re.compile(r"(?:python:|uv:(?:[\w.]+-)?python)(\d+)\.(\d+)")
_CI_KEY_RE = re.compile(
    r"^\s*(?:-\s*)?[\"']?(python[-_ ]?versions?|python)[\"']?\s*:\s*(.*)$", re.IGNORECASE
)


def scan_ci_or_dockerfile(facts: ProjectFacts, rel: str, lines: List[str]) -> None:
    """Python versions in CI configuration and Dockerfiles: images, version keys and lists."""
    list_indent: Optional[int] = None
    for number, raw in enumerate(lines, 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        if list_indent is not None:
            if stripped.startswith("-") and indent >= list_indent:
                if re.search(r"(?<![\w.])3\.\d+", stripped):
                    facts.add_python_pin(
                        rel, number, stripped, below=bool(minors_below_311(stripped))
                    )
                continue
            list_indent = None
        versions: List[str] = []
        image = _IMAGE_RE.search(raw)
        if image and image.group(1) == "3":
            versions.append(f"3.{image.group(2)}")
        key = _CI_KEY_RE.match(raw)
        if key and not key.group(2).split("#", 1)[0].strip():
            list_indent = indent
        elif key:
            versions.extend(re.findall(r"(?<![\w.])3\.\d+", key.group(2)))
        env = re.search(r"PYTHON_VERSION\s*[=:]\s*(.*)$", raw, re.IGNORECASE)
        if env:
            versions.extend(re.findall(r"(?<![\w.])3\.\d+", env.group(1)))
        if versions:
            facts.add_python_pin(
                rel, number, stripped, below=bool(minors_below_311(" ".join(versions)))
            )


# ---------------------------------------------------------------------------
# Python source
# ---------------------------------------------------------------------------


def sdk_name(name: Optional[str]) -> Optional[str]:
    """`name` when it is the qualified name of an SDK model, such as permit.UserRead."""
    if name is None or not name.startswith("permit."):
        return None
    last = name.rsplit(".", 1)[-1]
    return name if last[:1].isupper() and last not in NOT_MODELS else None


def dotted(node: ast.AST) -> Optional[str]:
    """`a.b.c` for a chain of attributes on a name, otherwise None."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def is_none(node: Optional[ast.AST]) -> bool:
    """Whether `node` is the literal None."""
    return isinstance(node, ast.Constant) and node.value is None


def bound_name(node: ast.AST) -> Optional[str]:
    """The name `node` binds as a binding site: a target, parameter, import, def or except."""
    if isinstance(node, ast.Name):
        return node.id if isinstance(node.ctx, (ast.Store, ast.Del)) else None
    if isinstance(node, ast.arg):
        return node.arg
    if isinstance(node, ast.alias):
        return None if node.name == "*" else node.asname or node.name.split(".", 1)[0]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return node.name
    if isinstance(node, ast.ExceptHandler):
        return node.name
    # match statements (Python 3.10+): `case Point(x=px)` and `case {**rest}` bind names too.
    name = getattr(node, "rest", None) if type(node).__name__ == "MatchMapping" else None
    if type(node).__name__ in ("MatchAs", "MatchStar"):
        name = getattr(node, "name", None)
    return name if isinstance(name, str) else None


def combined(kinds: Set[str]) -> str:
    """One kind for a value bound in several places."""
    if MAYBE in kinds:
        return MAYBE
    if len(kinds) == 1:
        return next(iter(kinds))
    return EITHER


# Errors `ast.parse` raises for text that is not code it can read: Python 3.8 to 3.10 refuse a
# NUL with ValueError, and nesting past the parser's limits raises MemoryError on 3.8 and
# RecursionError on later versions.
PARSE_ERRORS = (SyntaxError, ValueError, MemoryError, RecursionError)
# A Python file larger than this is skipped, not parsed: parsing takes about 1 KB per syntax-tree
# node. Scanning a file just under it takes about 200 MB for hand-written code, and 1.1 GB for the
# densest code. Hand-written modules stay below a third of it: Cython's ExprNodes.py is 0.67 MB.
MAX_PYTHON_BYTES = 2_000_000
_DOTTED_NAME = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")


def union_members(node: Optional[ast.AST]) -> List[ast.AST]:
    """The types an annotation allows: X | Y, Optional[X], Union[X, Y] and Annotated[X, ...].

    Also as a string. Annotated[X, ...] is FastAPI's way to inject a dependency, X.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            node = ast.parse(node.value, mode="eval").body
        except PARSE_ERRORS:
            return []
    if node is None:
        return []
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return union_members(node.left) + union_members(node.right)
    if isinstance(node, ast.Subscript):
        name = (dotted(node.value) or "").rsplit(".", 1)[-1]
        inner = node.slice
        if type(inner).__name__ == "Index":  # Python 3.8 wraps subscripts in ast.Index
            inner = getattr(inner, "value", inner)
        elements = inner.elts if isinstance(inner, ast.Tuple) else [inner]
        if name == "Annotated":
            return union_members(elements[0])
        if name == "Optional":
            return [*union_members(elements[0]), ast.Constant(value=None)]
        if name == "Union":
            return [member for element in elements for member in union_members(element)]
    return [node]


FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)
SCOPE_NODES = (*FUNCTIONS, *COMPREHENSIONS, ast.ClassDef, ast.Module)
CLIENT_MEMBERS = {"api", "elements", "pdp_api", "authorized_users"}

# A name, or a chain such as self.permit, in the scope that binds it: (id of the scope node, name).
Slot = Tuple[int, str]


class SourceScan:
    """The findings in one Python file."""

    def __init__(self, rel: str, source: bytes, tree: ast.Module) -> None:
        self.rel = rel
        # Each line in UTF-8, in which the AST gives columns, after decoding it as Python does: by
        # its coding cookie, with "\r\n" and "\r" made "\n".
        text = importlib.util.decode_source(source)
        self.source_lines = [line.encode("utf-8", "surrogatepass") for line in text.split("\n")]
        self.tree = tree
        self.findings: List[Finding] = []
        self.parents: Dict[ast.AST, ast.AST] = {}
        for parent in ast.walk(tree):
            for child in ast.iter_child_nodes(parent):
                self.parents[child] = parent
        self.bound: Dict[int, Set[str]] = {}
        self.declared_global: Dict[int, Set[str]] = {}
        self.declared_nonlocal: Dict[int, Set[str]] = {}
        # Every place a slot is bound, other than to None. A traced value counts only when it
        # accounts for all of them: a name also bound to something else may not hold it.
        self.sites: Dict[Slot, Set[int]] = {}
        self.imported: Dict[Slot, str] = {}
        self.import_sites: Dict[Slot, Set[int]] = {}
        # Each class in the file -> the classes in the file it derives from, directly or not.
        self.class_bases: Dict[int, List[ast.ClassDef]] = {}
        self.imports_permit = False
        self.client_annotations: Dict[Slot, Set[str]] = {}
        self.client_sites: Dict[Slot, Dict[int, str]] = {}
        self.handle_sites: Dict[Slot, Set[int]] = {}
        self.sdk_sites: Dict[Slot, Set[int]] = {}
        self.sdk_annotations: Set[Slot] = set()
        self.star_imports: Set[str] = set()
        self.loads: Optional[Dict[Slot, List[ast.Name]]] = None
        # The lines where the project uses PermitException as its own exception (R2).
        self.own_exception_lines: List[int] = []

    def run(self) -> List[Finding]:
        """Scan the file and return its findings."""
        self.collect_bindings()
        self.collect_imports()
        self.trace_values()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Call):
                self.check_call(node)
            elif isinstance(node, ast.ClassDef):
                self.check_class(node)
            elif isinstance(node, ast.Attribute):
                self.check_attribute(node)
            elif isinstance(node, ast.Name):
                self.check_name(node)
        return self.findings

    # -- helpers ---------------------------------------------------------------

    def add(self, node: ast.AST, change: str, safety: str, message: str) -> None:
        """Record a finding at `node`'s line."""
        self.findings.append(Finding(self.rel, getattr(node, "lineno", 1), change, safety, message))

    def source_of(self, node: ast.AST) -> str:
        """`node`'s source text, or `...` unless it is one line that `clipped` would leave as is.

        A message that names code quotes it whole or not at all, and never runs over lines.
        """
        line = getattr(node, "lineno", 0)
        start = getattr(node, "col_offset", None)
        end = getattr(node, "end_col_offset", None)
        if not 0 < line <= len(self.source_lines) or getattr(node, "end_lineno", None) != line:
            return "..."
        if start is None or end is None:
            return "..."
        segment = self.source_lines[line - 1][start:end].decode("utf-8", "replace")
        if len(segment) > QUOTE_LIMIT or "`" in segment or not segment.isprintable():
            return "..."
        return segment

    def qualname(self, node: ast.AST) -> Optional[str]:
        """The permit name `node` refers to through import aliases.

        After `from permit.sync import Permit as SP`, `SP.api` is `permit.sync.Permit.api`.
        """
        if isinstance(node, ast.Name):
            # A name also bound to something else, such as `UserRead = OwnModel`, may not hold it.
            slot = self.slot(node)
            if slot is None or not self.holds_only(slot, self.import_sites.get(slot)):
                return None
            return self.imported.get(slot)
        if isinstance(node, ast.Attribute):
            base = self.qualname(node.value)
            return f"{base}.{node.attr}" if base else None
        # A string annotation, such as "Permit". Only a dotted name is parsed: any other string,
        # such as the receiver of "\x00".join(...), is not a name.
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and _DOTTED_NAME.fullmatch(node.value)
        ):
            try:
                expression = ast.parse(node.value, mode="eval").body
            except SyntaxError:  # a keyword, such as "class"
                return None
            return self.qualname(expression)
        return None

    def star_import_rebinds(self) -> bool:
        """Whether a star import of another module follows one of permit's: it may rebind names."""
        permit_lines: List[int] = []
        other_lines: List[int] = []
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
                ours = node.level == 0 and (node.module or "").split(".", 1)[0] == "permit"
                (permit_lines if ours else other_lines).append(node.lineno)
        return bool(permit_lines) and any(line > min(permit_lines) for line in other_lines)

    # -- scopes ----------------------------------------------------------------

    def enclosing_scopes(self, node: ast.AST) -> Iterator[ast.AST]:
        """The scopes whose names `node` sees, innermost first.

        Defaults, annotations, decorators, base classes and a comprehension's first iterable are
        evaluated in the scope around the function, class or comprehension they belong to.
        """
        skip = False
        child = node
        parent = self.parents.get(node)
        while parent is not None:
            if (
                (
                    isinstance(parent, ast.arguments)
                    and (child in parent.defaults or child in parent.kw_defaults)
                )
                or (isinstance(parent, ast.arg) and child is parent.annotation)
                or (
                    isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and (child in parent.decorator_list or child is parent.returns)
                )
                or (
                    isinstance(parent, ast.ClassDef)
                    and (
                        child in parent.bases
                        or child in parent.keywords
                        or child in parent.decorator_list
                    )
                )
            ):
                skip = True
            elif isinstance(parent, ast.comprehension) and child is parent.iter:
                owner = self.parents.get(parent)
                skip = isinstance(owner, COMPREHENSIONS) and owner.generators[0] is parent
            if isinstance(parent, SCOPE_NODES):
                if skip:
                    skip = False
                else:
                    yield parent
            child, parent = parent, self.parents.get(parent)

    def innermost_scope(self, site: ast.AST) -> ast.AST:
        """The scope a binding site binds in; a walrus in a comprehension binds outside it."""
        parent = self.parents.get(site)
        walrus = isinstance(parent, ast.NamedExpr) and parent.target is site
        for scope in self.enclosing_scopes(site):
            if not (walrus and isinstance(scope, COMPREHENSIONS)):
                return scope
        return self.tree

    def resolve(self, node: ast.AST, name: str) -> ast.AST:
        """The scope that binds `name` where `node` uses it, following Python's rules."""
        nested = False
        for scope in self.enclosing_scopes(node):
            if isinstance(scope, ast.Module):
                return scope
            if isinstance(scope, ast.ClassDef):
                # A class body's names are visible in the body itself, not in its methods.
                if not nested and name in self.bound.get(id(scope), ()):
                    return scope
                continue
            nested = True
            if name in self.declared_global.get(id(scope), ()):
                return self.tree
            if name in self.bound.get(id(scope), ()):
                return scope
        return self.tree

    def enclosing_class(self, node: ast.AST) -> Optional[ast.ClassDef]:
        """The class `node` is in, if any."""
        current = self.parents.get(node)
        while current is not None and not isinstance(current, ast.ClassDef):
            current = self.parents.get(current)
        return current

    def slot(self, node: ast.AST) -> Optional[Slot]:
        """Where the value `node` names is bound: its scope, or the class for self.x and cls.x."""
        key = dotted(node)
        if key is None:
            return None
        root = key.split(".", 1)[0]
        if "." in key and root in ("self", "cls"):
            owner = self.enclosing_class(node)
            if owner is not None:
                return (id(owner), key)
        return (id(self.resolve(node, root)), key)

    def target_slots(self, target: ast.AST) -> List[Slot]:
        """The slots an assignment target binds. A name in a class body is also self.name."""
        slot = self.slot(target)
        if slot is None:
            return []
        slots = [slot]
        if isinstance(target, ast.Name):
            scope = self.resolve(target, target.id)
            if isinstance(scope, ast.ClassDef):
                slots.append((id(scope), f"self.{target.id}"))
        # A base class's methods run on the subclass's instances too, so self.x in a subclass is
        # also self.x in each base the file defines.
        for owner, key in list(slots):
            if key.startswith(("self.", "cls.")):
                slots.extend((id(base), key) for base in self.class_bases.get(owner, []))
        return slots

    def collect_bindings(self) -> None:
        """Which names each scope binds, and every site that binds a slot."""
        for node in ast.walk(self.tree):
            if isinstance(node, (ast.Global, ast.Nonlocal)):
                declared = (
                    self.declared_global if isinstance(node, ast.Global) else self.declared_nonlocal
                )
                declared.setdefault(id(self.innermost_scope(node)), set()).update(node.names)
        sites: List[Tuple[str, ast.AST]] = []
        for node in ast.walk(self.tree):
            name = bound_name(node)
            if name is None:
                continue
            sites.append((name, node))
            scope = id(self.innermost_scope(node))
            elsewhere = self.declared_global.get(scope, set()) | self.declared_nonlocal.get(
                scope, set()
            )
            if name not in elsewhere:
                self.bound.setdefault(scope, set()).add(name)
        self.collect_class_bases()
        for name, node in sites:
            # `class UserRead(UserRead)` keeps the name's meaning: a subclass of what it named.
            subclass_of_itself = isinstance(node, ast.ClassDef) and any(
                isinstance(base, ast.Name) and base.id == name for base in node.bases
            )
            if self.binds_none(node) or subclass_of_itself:
                continue
            named = isinstance(node, ast.Name)
            slots = self.target_slots(node) if named else [(id(self.resolve(node, name)), name)]
            for slot in slots:
                self.sites.setdefault(slot, set()).add(id(node))
        for node in ast.walk(self.tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.ctx, ast.Store)
                and not self.binds_none(node)
            ):
                for slot in self.target_slots(node):
                    self.sites.setdefault(slot, set()).add(id(node))

    def collect_class_bases(self) -> None:
        """Each class's bases among the classes this file defines, directly or through others."""
        classes: Dict[Slot, List[ast.ClassDef]] = {}
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ClassDef):
                classes.setdefault((id(self.innermost_scope(node)), node.name), []).append(node)
        for found in classes.values():
            for node in found:
                bases: List[ast.ClassDef] = []
                pending = [node]
                while pending:
                    for base in pending.pop().bases:
                        slot = self.slot(base) if isinstance(base, ast.Name) else None
                        for parent in classes.get(slot, []) if slot is not None else []:
                            if parent is not node and all(parent is not seen for seen in bases):
                                bases.append(parent)
                                pending.append(parent)
                if bases:
                    self.class_bases[id(node)] = bases

    def binds_none(self, target: ast.AST) -> bool:
        """`x = None` or `x: T` with no value: a placeholder, not another value `x` may hold."""
        parent = self.parents.get(target)
        if isinstance(parent, ast.Assign) and target in parent.targets:
            return is_none(parent.value)
        if isinstance(parent, ast.AnnAssign) and parent.target is target:
            return parent.value is None or is_none(parent.value)
        return False

    # -- traced values ---------------------------------------------------------

    def bind(self, table: Dict[Slot, Set[int]], target: ast.AST) -> None:
        """Record in `table` that `target` binds its slots here."""
        for slot in self.target_slots(target):
            table.setdefault(slot, set()).add(id(target))

    def bind_client(self, target: ast.AST, kind: str) -> None:
        """Record that `target` binds a client of `kind` here."""
        for slot in self.target_slots(target):
            self.client_sites.setdefault(slot, {})[id(target)] = kind

    def holds_only(self, slot: Optional[Slot], site_ids: Optional[Set[int]]) -> bool:
        """Whether the traced sites account for every site that binds the slot."""
        return (
            slot is not None
            and bool(site_ids)
            and self.sites.get(slot, set()) <= (site_ids or set())
        )

    def client_kind(self, node: ast.AST) -> Optional[str]:
        """ASYNC, SYNC, EITHER or MAYBE when `node` is traced to a permit client, otherwise None."""
        if isinstance(node, ast.Call):
            return self.class_kind(node.func)
        slot = self.slot(node)
        if slot is None:
            return None
        annotated = self.client_annotations.get(slot)
        if annotated:
            return combined(annotated)
        assigned = self.client_sites.get(slot)
        if not assigned:
            return None
        if not self.holds_only(slot, set(assigned)):
            return MAYBE
        return combined(set(assigned.values()))

    def is_client(self, node: ast.AST) -> bool:
        """Whether `node` is traced to a permit client."""
        return self.client_kind(node) in CLIENTS

    def class_kind(self, annotation: Optional[ast.AST]) -> Optional[str]:
        """ASYNC, SYNC or EITHER for an annotation that allows only permit clients and None."""
        kinds = set()
        for member in union_members(annotation):
            name = self.qualname(member)
            if name in ASYNC_CLIENTS:
                kinds.add(ASYNC)
            elif name in SYNC_CLIENTS:
                kinds.add(SYNC)
            elif not is_none(member):
                # Union[Permit, Github]: the value may be another client.
                return None
        return combined(kinds) if kinds else None

    def is_api_handle(self, node: ast.AST) -> bool:
        """Whether `node` holds a client's `.api` wherever it is bound."""
        slot = self.slot(node)
        return slot is not None and self.holds_only(slot, self.handle_sites.get(slot))

    def client_behind(self, func: ast.AST) -> Optional[ast.AST]:
        """The client before `.api`, `.elements`, `.pdp_api` or `.authorized_users` in a chain."""
        node = func
        while isinstance(node, ast.Attribute):
            if node.attr in CLIENT_MEMBERS and self.is_client(node.value):
                return node.value
            node = node.value
        return None

    def api_receiver(self, func: ast.Attribute) -> Tuple[Optional[ast.AST], bool]:
        """(the expression holding `.api`, whether it is a traced client) for x.api....method."""
        node: ast.AST = func.value
        while isinstance(node, ast.Attribute):
            if node.attr == "api":
                return node.value, self.is_client(node.value)
            node = node.value
        if self.is_api_handle(node):
            return node, True
        return None, False

    def is_api_call(self, node: ast.AST) -> bool:
        """A call through a traced client that returns an SDK model, like permit.api.users.get()."""
        if isinstance(node, ast.Await):
            node = node.value
        if not isinstance(node, ast.Call):
            return False
        if self.client_behind(node.func) is not None:
            return True
        root = node.func
        while isinstance(root, ast.Attribute):
            root = root.value
        return self.is_api_handle(root)

    def sdk_class(self, node: ast.AST) -> Optional[str]:
        """The qualified name of the SDK model class `node` names, imported from permit."""
        return sdk_name(self.qualname(node))

    def is_sdk_value(self, node: ast.AST) -> bool:
        """Whether `node` is an SDK class, an API call's result, or a name holding one."""
        if self.sdk_class(node) is not None or self.is_api_call(node):
            return True
        slot = self.slot(node)
        if slot in self.sdk_annotations:
            return True
        return slot is not None and self.holds_only(slot, self.sdk_sites.get(slot))

    # -- imports ---------------------------------------------------------------

    def import_as(self, alias: ast.alias, qualname: str) -> None:
        """Record that the name `alias` binds refers to `qualname`."""
        name = bound_name(alias)
        if name is not None:
            slot = (id(self.resolve(alias, name)), name)
            # The walk meets a try body's import before the fallback in its except clause, and the
            # body's import is the one that runs where it can.
            self.imported.setdefault(slot, qualname)
            self.import_sites.setdefault(slot, set()).add(id(alias))

    def collect_imports(self) -> None:
        """Follow the permit and pydantic imports, and check each permit import."""
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    if top in TRACED_MODULES:
                        self.import_as(alias, alias.name if alias.asname else top)
                    if top == "permit":
                        self.imports_permit = True
                        self.check_removed_module(node, alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                top = node.module.split(".", 1)[0]
                if top not in TRACED_MODULES:
                    continue
                if top == "permit":
                    self.imports_permit = True
                    self.check_removed_module(node, node.module)
                for alias in node.names:
                    if alias.name == "*":
                        if top == "permit":
                            self.star_imports.add(node.module)
                        continue
                    self.import_as(alias, f"{node.module}.{alias.name}")
                    if top == "permit":
                        self.check_removed(node, node.module, alias.name)

    def check_removed_module(self, node: ast.stmt, module: str) -> None:
        """Flag an import of a module permit 4 removed."""
        fix = REMOVED_MODULES.get(module)
        if fix is not None and isinstance(node, ast.Import):
            self.add(node, "R7", REVIEW, f"{module} does not exist in permit 4: {fix}")

    def check_removed(self, node: ast.AST, module: str, name: str, *, star: bool = False) -> None:
        """Flag a name permit 4 removed, or one that is pydantic 2's now.

        `star` means `node` is a name a star import of `module` binds.
        """
        if module == DEPRECATED_MODULE:
            home = DEPRECATED_MODULE_NAMES.get(name)
            if home is not None:
                message = f"{module} does not exist in permit 4: import {name} from {home}"
                self.add(node, "R7", SAFE, message)
            else:
                message = (
                    f"{module} does not exist in permit 4, and {name} has no replacement there: "
                    "define what you need in your own code"
                )
                self.add(node, "R7", REVIEW, message)
            return
        entry = REMOVED.get((module, name))
        if entry is None and module in REMOVED_MODULES:
            entry = ("R7", REVIEW, f"{module} has no replacement: define what you need yourself")
        if entry is not None:
            change, safety, message = entry
            message = f"{module}.{name} does not exist in permit 4: {message}"
            if change == "R2":
                safety, message = self.exception_fix(node, f"{module}.{name}", message)
            if star and self.star_import_rebinds():
                safety = REVIEW
                message += "; a later star import may bind the name too: check that it is permit's"
            self.add(node, change, safety, message)
            return
        entry = PYDANTIC_2_NAMES.get((module, name))
        if entry is not None:
            change, safety, message = entry
            self.add(node, change, safety, f"{module}.{name}: {message}")

    @staticmethod
    def is_removed(name: Optional[str]) -> bool:
        """Whether `name` is a module or name permit 4 removed, so its attributes are reported."""
        if name is None:
            return False
        module, _, attr = name.rpartition(".")
        return (
            name in REMOVED_MODULES
            or module in REMOVED_MODULES
            or (module, attr) in REMOVED
            or module == DEPRECATED_MODULE
        )

    def check_name(self, node: ast.Name) -> None:
        """A removed name after a star import of permit, and pydantic.v1's ValidationError."""
        if not isinstance(node.ctx, ast.Load):
            return
        self.check_v1_validation_error(node)
        name = self.qualname(node)
        if name in EXCEPTION_NAMES and not self.caught_only(node, set()):
            # `from permit import PermitException`: the import is reported, and so is each use
            # that does more than catch it.
            self.own_exception_lines.append(node.lineno)
            self.add(node, "R2", REVIEW, f"{name}: {_OWN_EXCEPTION_FIX}")
        if not self.star_imports:
            return
        if self.resolve(node, node.id) is not self.tree or node.id in self.bound.get(
            id(self.tree), set()
        ):
            return
        for module in sorted(self.star_imports):
            if (module, node.id) in REMOVED:
                self.check_removed(node, module, node.id, star=True)
                return

    def exception_fix(self, node: ast.AST, name: str, message: str) -> Tuple[str, str]:
        """R2's safety and message for an import of PermitException, or a use of it.

        Renaming it to PermitConnectionError is SAFE only where the code just catches it: an
        import is SAFE when each of its uses in the file is.
        """
        if isinstance(node, ast.ImportFrom):
            uses: List[ast.Name] = []
            for alias in node.names:
                bound = bound_name(alias)
                if alias.name == name.rsplit(".", 1)[-1] and bound is not None:
                    slot = (id(self.resolve(alias, bound)), bound)
                    uses.extend(self.name_loads().get(slot, []))
            if not uses:
                return REVIEW, (
                    f"{message}. This file does not use it: if another module imports it from "
                    "here, that module's uses decide the edit"
                )
            others = [use.lineno for use in uses if not self.caught_only(use, set())]
            if not others:
                return SAFE, message
            return (
                REVIEW,
                f"{message}; but this file also uses it as its own exception: see line {others[0]}",
            )
        if self.caught_only(node, set()):
            return SAFE, message
        self.own_exception_lines.append(getattr(node, "lineno", 1))
        return REVIEW, f"{name}: {_OWN_EXCEPTION_FIX}"

    def caught_only(self, node: ast.AST, seen: Set[Slot]) -> bool:
        """Whether the exception class `node` reads is only caught, never raised or built.

        Caught means in an except clause, isinstance(), issubclass(), pytest.raises() or
        assertRaises(): directly, in a tuple, or through a name that holds either. A statement of
        the name alone only looks it up, which the rename keeps as it was.
        """
        child, parent = node, self.parents.get(node)
        if isinstance(parent, ast.Expr):
            return True
        if isinstance(parent, ast.Tuple):
            child, parent = parent, self.parents.get(parent)
        if isinstance(parent, ast.ExceptHandler):
            return child is parent.type
        if isinstance(parent, ast.Call):
            func = parent.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            index = CATCHING_CALLS.get(called)
            return index is not None and index < len(parent.args) and parent.args[index] is child
        value: Optional[ast.expr] = None
        if isinstance(parent, ast.Assign) and len(parent.targets) == 1:
            target, value = parent.targets[0], parent.value
        elif isinstance(parent, ast.AnnAssign):
            target, value = parent.target, parent.value
        else:
            return False
        if not isinstance(target, ast.Name) or child is not value:
            return False
        slot = self.slot(target)
        if slot is None or slot in seen:
            return slot is not None
        seen.add(slot)
        uses = self.name_loads().get(slot, [])
        return bool(uses) and all(self.caught_only(use, seen) for use in uses)

    def name_loads(self) -> Dict[Slot, List[ast.Name]]:
        """Each name the file reads, by the slot it reads."""
        if self.loads is None:
            self.loads = {}
            for node in ast.walk(self.tree):
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                    slot = self.slot(node)
                    if slot is not None:
                        self.loads.setdefault(slot, []).append(node)
        return self.loads

    def check_v1_validation_error(self, node: ast.AST) -> None:
        """Flag pydantic.v1's ValidationError where the code also uses permit (M3)."""
        if not self.imports_permit or self.qualname(node) not in V1_VALIDATION_ERRORS:
            return
        self.add(
            node,
            "M3",
            REVIEW,
            "SDK models and methods raise pydantic.ValidationError in permit 4, which "
            "pydantic.v1.ValidationError does not catch: catch pydantic.ValidationError, and keep "
            "pydantic.v1's only if this code also validates the project's own pydantic v1 models",
        )

    # -- tracing ---------------------------------------------------------------

    def trace_values(self) -> None:
        """Record the names holding clients, `client.api` handles and SDK models."""
        for node in ast.walk(self.tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for argument in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
                    self.annotate([(id(node), argument.arg)], argument.annotation)
            elif isinstance(node, ast.AnnAssign):
                self.annotate(self.target_slots(node.target), node.annotation)
        # Assignments after annotations, twice, so that `b = a` sees what `a` holds in either order.
        for _ in range(2):
            for node in ast.walk(self.tree):
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        self.trace_assignment(target, node.value)
                elif isinstance(node, ast.AnnAssign) and node.value is not None:
                    self.trace_assignment(node.target, node.value)
                elif isinstance(node, (ast.For, ast.AsyncFor)) and self.is_api_call(node.iter):
                    self.bind(self.sdk_sites, node.target)

    def annotate(self, slots: List[Slot], annotation: Optional[ast.AST]) -> None:
        """A client or SDK model annotation decides what a name holds, whatever it is assigned."""
        kind = self.class_kind(annotation)
        if kind is not None:
            for slot in slots:
                self.client_annotations.setdefault(slot, set()).add(kind)
        elif self.model_annotation(annotation):
            self.sdk_annotations.update(slots)

    def model_annotation(self, annotation: Optional[ast.AST]) -> bool:
        """UserRead, Optional[UserRead] or "UserRead | None", for a model imported from permit."""
        members = [member for member in union_members(annotation) if not is_none(member)]
        return bool(members) and all(
            (self.sdk_class(member) or "").rsplit(".", 1)[0] in MODEL_MODULES for member in members
        )

    def trace_assignment(self, target: ast.AST, value: ast.AST) -> None:
        """Record what `target` holds after `target = value`."""
        if isinstance(value, ast.Await):
            value = value.value
        kind = self.client_kind(value)
        if kind is not None:
            self.bind_client(target, kind)
        elif (
            isinstance(value, ast.Attribute) and value.attr == "api" and self.is_client(value.value)
        ):
            self.bind(self.handle_sites, target)
        elif self.is_api_call(value) or (
            isinstance(value, ast.Call) and self.is_model_construction(value)
        ):
            self.bind(self.sdk_sites, target)

    def is_model_construction(self, call: ast.Call) -> bool:
        """UserRead(...) or UserRead.parse_obj(...) for a class imported from permit."""
        if self.sdk_class(call.func) is not None:
            return True
        return isinstance(call.func, ast.Attribute) and self.sdk_class(call.func.value) is not None

    # -- checks ----------------------------------------------------------------

    def check_call(self, node: ast.Call) -> None:
        """Run the checks on a call."""
        func = node.func
        self.check_log_setting(node)
        self.check_parse_obj_as(node)
        self.check_root_keyword(node)
        if not isinstance(func, ast.Attribute):
            return
        self.check_flat_call(node, func)
        self.check_add_user(node, func)
        self.check_detailed_key(node, func)
        self.check_v1_method(node, func)

    def api_method_receiver(self, func: ast.Attribute, group: str) -> Optional[Tuple[str, str]]:
        """(the receiver's text, why it is untraced or "") for `<x>.<group>.<method>(...)`."""
        if not (isinstance(func.value, ast.Attribute) and func.value.attr == group):
            return None
        holder, traced = self.api_receiver(func.value)
        receiver = self.source_of(func.value)
        if traced:
            return receiver, ""
        if holder is None and not self.imports_permit:
            return None
        return receiver, f"`{receiver}` is not traced to a permit client's .api in this file"

    def check_flat_call(self, node: ast.Call, func: ast.Attribute) -> None:
        """Flag a removed flat method on `client.api`, with its replacement."""
        if func.attr not in FLAT_METHODS:
            return
        via_api = False
        untraced = ""
        if isinstance(func.value, ast.Attribute) and func.value.attr == "api":
            via_api = True
            client = self.source_of(func.value.value)
            if not self.is_client(func.value.value):
                untraced = f"`{client}` is not traced to a permit client in this file"
        elif self.is_api_handle(func.value):
            client = f"<the client behind {self.source_of(func.value)}>"
        elif (
            isinstance(func.value, ast.Name)
            and func.value.id.endswith("api")
            and self.imports_permit
        ):
            # Named like a `client.api` handle, but bound to something this file doesn't trace.
            client = f"<the client behind {func.value.id}>"
            untraced = f"`{func.value.id}` is not traced to a permit client's .api in this file"
        else:
            return
        traced = not untraced
        replacement, renames = FLAT_METHODS[func.attr]
        if not via_api and replacement.startswith("api."):
            target = f"{self.source_of(func.value)}.{replacement[len('api.') :]}"
        else:
            target = f"{client}.{replacement}"
        starred = any(isinstance(arg, ast.Starred) for arg in node.args) or any(
            keyword.arg is None for keyword in node.keywords
        )
        if renames is None:
            argument = self.assignment_argument(node)
            detail = f"use {target}({argument or '...'})"
            safe = traced and argument is not None
        else:
            renamed = [
                f"{kw.arg}= to {renames[kw.arg]}=" for kw in node.keywords if kw.arg in renames
            ]
            detail = f"use {target}(...)" + (f" and rename {', '.join(renamed)}" if renamed else "")
            safe = traced and not starred
        if not traced:
            detail = f"{untraced}; if it is one, {detail}"
        if target.startswith("<"):
            # api = permit.api; api.elements_login_as(...): the edit needs the client's name.
            safe = False
        self.add(
            node,
            "R1",
            SAFE if safe else REVIEW,
            f"permit.api.{func.attr}() is removed in permit 4: {detail}",
        )

    def assignment_argument(self, node: ast.Call) -> Optional[str]:
        """The dict that replaces assign_role(user_key, role_key, tenant_key)'s three arguments.

        None when the call's arguments don't map to the three, or one can't be quoted whole.
        """
        order = ["user", "role", "tenant"]
        if any(isinstance(arg, ast.Starred) for arg in node.args) or len(node.args) > len(order):
            return None
        values = {order[index]: self.source_of(arg) for index, arg in enumerate(node.args)}
        for keyword in node.keywords:
            if keyword.arg not in ASSIGNMENT_KEYS:
                return None
            values[ASSIGNMENT_KEYS[keyword.arg]] = self.source_of(keyword.value)
        if set(values) != set(order) or "..." in values.values():
            return None
        return "{" + ", ".join(f'"{name}": {values[name]}' for name in order) + "}"

    def check_add_user(self, node: ast.Call, func: ast.Attribute) -> None:
        """Flag tenants.add_user(), which permit 4 removed in favour of create_user()."""
        if func.attr != "add_user":
            return
        receiver = self.api_method_receiver(func, "tenants")
        if receiver is None:
            return
        tenants, untraced = receiver
        detail = (
            f"use {tenants}.create_user(...), which takes the same arguments and sends the same "
            "request"
        )
        if untraced:
            detail = f"{untraced}; if it is one, {detail}"
        self.add(
            node,
            "R3",
            REVIEW if untraced else SAFE,
            f"tenants.add_user() is removed in permit 4: {detail}",
        )

    def check_detailed_key(self, node: ast.Call, func: ast.Attribute) -> None:
        """Flag resource_instances.list() given detailed_key, or a fifth positional argument."""
        if func.attr != "list":
            return
        receiver = self.api_method_receiver(func, "resource_instances")
        if receiver is None:
            return
        instances, untraced = receiver
        keyword = next((kw for kw in node.keywords if kw.arg == "detailed_key"), None)
        if keyword is None and len(node.args) < 5:
            return
        dropped = (
            keyword is not None
            and len(node.args) < 5
            and isinstance(keyword.value, ast.Constant)
            and keyword.value.value in (None, False)
        )
        if dropped:
            detail = (
                "drop the argument: list() without it returns the instances without details, "
                "as this call asked"
            )
        else:
            detail = (
                f"for details, use {instances}.list_detailed(...) with the same filters as "
                "keywords. It returns one page: the instances are in .data, and its search_key "
                "matches a key or id exactly. Pass search_key by keyword"
            )
        if untraced:
            detail = f"{untraced}; if it is one, {detail}"
        self.add(
            node,
            "R4",
            SAFE if dropped and not untraced else REVIEW,
            f"resource_instances.list() takes no detailed_key in permit 4, and raises "
            f"ValidationError for it: {detail}",
        )

    def check_log_setting(self, node: ast.Call) -> None:
        """Flag the json log setting in a client, PermitConfig or LoggerConfig call."""
        name = self.qualname(node.func)
        message = (
            "the json log setting (log_as_json) is removed in permit 4, which ignores it; the SDK "
            "never applied it: remove it. For JSON logs, replace loguru's default sink: "
            "logger.remove(), then logger.add(sys.stderr, serialize=True)"
        )
        if name in LOGGER_CONFIG_CLASSES:
            for keyword in node.keywords:
                if keyword.arg in ("json", "log_as_json"):
                    self.add(keyword.value, "R5", SAFE, message)
            return
        if name not in ASYNC_CLIENTS | SYNC_CLIENTS | CONFIG_CLASSES:
            return
        for keyword in node.keywords:
            if keyword.arg != "log" or not isinstance(keyword.value, ast.Dict):
                continue
            for key in keyword.value.keys:
                if isinstance(key, ast.Constant) and key.value in ("json", "log_as_json"):
                    self.add(key, "R5", SAFE, message)

    def check_parse_obj_as(self, node: ast.Call) -> None:
        """Flag parse_obj_as() given an SDK model."""
        if self.qualname(node.func) not in PARSE_OBJ_AS or not node.args:
            return
        if not any(self.sdk_class(part) for part in ast.walk(node.args[0])):
            return
        self.add(
            node,
            "M1",
            REVIEW,
            "the SDK's models are pydantic 2 models: use pydantic.TypeAdapter(T)."
            "validate_python(data) in place of parse_obj_as(T, data)",
        )

    def check_root_keyword(self, node: ast.Call) -> None:
        """Flag EmailConfigurationCreate(__root__=...)."""
        name = self.sdk_class(node.func) or ""
        if name.rsplit(".", 1)[-1] not in ROOT_MODELS:
            return
        if any(keyword.arg == "__root__" for keyword in node.keywords):
            self.add(
                node,
                "M8",
                REVIEW,
                f"{name.rsplit('.', 1)[-1]} is a pydantic 2 RootModel: pass the configuration "
                "itself, not __root__=",
            )

    def check_v1_method(self, node: ast.Call, func: ast.Attribute) -> None:
        """Flag a pydantic v1 method called on an SDK model, with its pydantic 2 name."""
        if func.attr not in V1_METHODS or not self.is_sdk_value(func.value):
            return
        v2_name, shared = V1_METHODS[func.attr]
        unsupported = [
            keyword.arg or "**"
            for keyword in node.keywords
            if shared is not None and keyword.arg not in shared
        ]
        if func.attr in ("parse_obj", "parse_raw") and len(node.args) != 1:
            unsupported.append("the arguments")
        message = (
            f"SDK models are pydantic 2 models in permit 4, where .{func.attr}() is deprecated "
            f"and warns: use .{v2_name}()"
        )
        if unsupported:
            self.add(node, "M1", REVIEW, f"{message}, which does not take {', '.join(unsupported)}")
        elif func.attr == "copy" and not self.is_model(func.value):
            self.add(node, "M1", REVIEW, f"{message} if this is a model, not a list")
        else:
            self.add(node, "M1", SAFE, message)

    def is_model(self, node: ast.AST) -> bool:
        """An SDK class, or a name annotated with one: not an API call's result, maybe a list."""
        return self.sdk_class(node) is not None or self.slot(node) in self.sdk_annotations

    def check_class(self, node: ast.ClassDef) -> None:
        """Flag pydantic v1's Config, validators and Field in a subclass of an SDK model.

        The subclass may derive from the SDK model through classes of its own in this file.
        """
        inherited = [base for parent in self.class_bases.get(id(node), []) for base in parent.bases]
        if not any(self.sdk_class(base) for base in [*node.bases, *inherited]):
            return
        intro = f"{node.name} subclasses an SDK model, a pydantic 2 model in permit 4: "
        for item in node.body:
            if isinstance(item, ast.ClassDef) and item.name == "Config":
                if any(self.qualname(base) in V1_BASE_CONFIGS for base in item.bases):
                    reason = (
                        "defining the class raises TypeError, as permit 4 refuses a Config "
                        "derived from pydantic.v1's BaseConfig"
                    )
                else:
                    reason = (
                        "pydantic 2 warns that class-based config is deprecated, and ignores "
                        "the keys it renamed, such as orm_mode"
                    )
                self.add(
                    item,
                    "M2",
                    REVIEW,
                    intro + reason + ": replace `class Config:` with "
                    "`model_config = ConfigDict(...)`, with the settings' pydantic 2 names",
                )
            elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for decorator in item.decorator_list:
                    target = decorator.func if isinstance(decorator, ast.Call) else decorator
                    problem = V1_VALIDATORS.get(self.qualname(target) or "")
                    if problem is not None:
                        self.add(decorator, "M2", REVIEW, intro + problem)
            elif isinstance(item, (ast.Assign, ast.AnnAssign)):
                for field in self.v1_fields(item):
                    self.add(
                        field,
                        "M2",
                        REVIEW,
                        intro + "defining the class raises TypeError, as permit 4 refuses a "
                        "pydantic.v1 Field, as a default or in an annotation: use pydantic.Field",
                    )

    def v1_fields(self, item: Union[ast.Assign, ast.AnnAssign]) -> List[ast.Call]:
        """The pydantic.v1 Field calls of a class attribute: its default, or in its annotation."""
        calls = [item.value] if isinstance(item.value, ast.Call) else []
        if isinstance(item, ast.AnnAssign):
            calls.extend(node for node in ast.walk(item.annotation) if isinstance(node, ast.Call))
        return [call for call in calls if self.qualname(call.func) in V1_FIELDS]

    def check_attribute(self, node: ast.Attribute) -> None:
        """Flag removed names, pydantic v1 attributes, __root__ and log_as_json."""
        name = self.qualname(node)
        parent = self.parents.get(node)
        # permit.api.deprecated.UsersApi: report the name, not the module before it as well.
        outer_reported = isinstance(parent, ast.Attribute) and self.is_removed(
            self.qualname(parent)
        )
        if name is not None and not outer_reported:
            module, _, attr = name.rpartition(".")
            self.check_removed(node, module, attr)
        self.check_v1_validation_error(node)
        if node.attr in V1_ATTRIBUTES and self.is_sdk_value(node.value):
            replacement, safety = V1_ATTRIBUTES[node.attr]
            message = f"SDK models are pydantic 2 models in permit 4: use .{replacement}"
            if node.attr == "__fields__":
                message += ", whose values are FieldInfo: `field.required` is `field.is_required()`"
            self.add(node, "M1", safety, message)
        if node.attr == "__root__" and self.is_sdk_value(node.value):
            self.add(
                node,
                "M8",
                SAFE,
                "EmailConfigurationCreate and EmailConfigurationRead are pydantic 2 RootModels in "
                "permit 4: use .root",
            )
        if node.attr == "log_as_json" and isinstance(node.ctx, ast.Load) and self.imports_permit:
            self.add(
                node,
                "R5",
                REVIEW,
                "LoggerConfig.log_as_json is removed in permit 4, and reading it raises "
                "AttributeError. The SDK never applied it: drop what depends on it",
            )


# ---------------------------------------------------------------------------
# Project walk
# ---------------------------------------------------------------------------


class Project:
    """A project directory: its files, what they declare and the findings in them."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.real_root = root.resolve()
        self.facts = ProjectFacts()
        self.skipped: List[Dict[str, str]] = []
        self.own_dir = Path(__file__).resolve().parent.parent
        # Where the project uses PermitException as its own exception, as path:line (R2).
        self.own_exceptions: List[str] = []

    def files(self) -> Iterator[Path]:
        """Every Python and configuration file to scan, outside environments, builds and skills.

        A directory the walk can't list, and a file that is not a regular file in the project, are
        recorded as skipped.
        """
        for directory, subdirectories, filenames in os.walk(self.root, onerror=self.skip_directory):
            here = Path(directory)
            subdirectories[:] = sorted(
                name for name in subdirectories if self.walks_into(here / name)
            )
            for filename in sorted(filenames):
                path = here / filename
                wanted = filename.endswith(".py") or self.config_kind(path) is not None
                if wanted and self.inside(path):
                    yield path

    def walks_into(self, directory: Path) -> bool:
        """Whether the walk enters `directory`: no environment, cache, build, skill or checkout.

        A nested git checkout, such as a worktree, a clone or a submodule, has its own dependencies
        and is scanned on its own, so it is recorded as skipped.
        """
        name = directory.name
        # os.path's checks return False on any OSError, such as a directory the user can't enter,
        # where Path's raise it before Python 3.14. The walk then records that directory.
        if (
            name in SKIP_DIRS
            or name.endswith(".egg-info")
            or os.path.exists(directory / "pyvenv.cfg")  # noqa: PTH110 - see above
            or os.path.isdir(directory / "conda-meta")  # noqa: PTH112 - see above
            or os.path.isfile(directory / "CACHEDIR.TAG")  # noqa: PTH113 - see above
            or (
                MIGRATION_SKILL_RE.fullmatch(name) is not None
                and os.path.isfile(directory / "SKILL.md")  # noqa: PTH113 - see above
            )
            or directory.resolve() == self.own_dir
        ):
            return False
        if os.path.lexists(directory / ".git"):
            reason = "a separate git checkout: scan it alone"
            self.skip(self.rel(directory), reason)
            return False
        return True

    def skip(self, path: str, reason: str) -> None:
        """Record a path the scan did not read; the reason, which may name files, on one line."""
        self.skipped.append({"path": path, "reason": clipped(reason)})

    def small_enough(self, path: Path) -> bool:
        """Whether a Python file is small enough to parse; a larger one is recorded as skipped."""
        try:
            size = path.stat().st_size
        except OSError:
            return True  # parse() reads it, and records why it can't
        if size <= MAX_PYTHON_BYTES:
            return True
        reason = "too large to scan, most likely generated: review it by hand"
        self.skip(self.rel(path), f"{reason} ({size / 1_000_000:.1f} MB)")
        return False

    def skip_directory(self, error: OSError) -> None:
        """Record a directory the walk can't list, such as one the user can't read."""
        reason = f"{type(error).__name__}: {error}"
        self.skip(self.rel(Path(error.filename)), reason)

    def inside(self, path: Path) -> bool:
        """Whether `path`, links followed, is a regular file in the project.

        Anything else is recorded as skipped and never read: a link or include that leads out of the
        project, a FIFO or device, whose read may never end, and a path that can't be reached.
        """
        try:
            real = path.resolve()
            if real.parts[: len(self.real_root.parts)] != self.real_root.parts:
                reason = "outside the project"
            elif not stat.S_ISREG(real.stat().st_mode):
                reason = "not a regular file"
            else:
                return True
        except (OSError, RuntimeError) as error:  # RuntimeError: a link loop, before Python 3.13
            reason = f"{type(error).__name__}: {error}"
        try:
            shown = os.path.relpath(path, self.root)
        except ValueError:  # an include on another drive, on Windows
            shown = str(path)
        self.skip(shown.replace(os.sep, "/"), reason)
        return False

    def rel(self, path: Path) -> str:
        """`path` relative to the project root, with forward slashes."""
        return path.relative_to(self.root).as_posix()

    def read_lines(self, path: Path) -> Optional[List[str]]:
        """The file's lines, or None when it cannot be read, which is recorded as skipped."""
        try:
            return path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as error:
            self.skip(self.rel(path), str(error))
            return None

    def parse(self, path: Path) -> Optional[Tuple[bytes, ast.Module]]:
        """A Python file's source and syntax tree, or None when it can't be read or parsed."""
        try:
            source = path.read_bytes()
            return source, ast.parse(source, filename=str(path))
        except (OSError, *PARSE_ERRORS) as error:
            self.skip(self.rel(path), f"{type(error).__name__}: {error}")
            return None

    def scan(self) -> List[Finding]:
        """Read the configuration, then every Python file, and return the sorted findings."""
        self.facts = ProjectFacts()
        self.skipped = []
        self.own_exceptions = []
        python_files: List[Path] = []
        requirement_files: List[Tuple[Path, List[str]]] = []
        for path in self.files():
            name = path.name
            rel = self.rel(path)
            if name.endswith(".py") and self.small_enough(path):
                python_files.append(path)
            if name == "setup.py":
                continue
            kind = self.config_kind(path)
            if kind is None:
                continue
            lines = self.read_lines(path)
            if lines is None:
                continue
            self.scan_config(kind, rel, lines)
            if kind == "requirements":
                requirement_files.append((path, lines))
        self.scan_included_requirements(requirement_files)

        # One file's syntax tree at a time, so the memory the scan takes follows the largest file,
        # not the size of the project.
        findings: List[Finding] = []
        for path in python_files:
            parsed = self.parse(path)
            if parsed is None:
                continue
            source, tree = parsed
            if path.name == "setup.py":
                scan_setup_py(self.facts, self.rel(path), tree)
            findings.extend(self.scan_source(path, source, tree))
        findings.extend(self.facts.findings)
        findings.extend(self.requirement_findings())
        findings = [self.with_own_exception(finding) for finding in findings]
        self.skipped.sort(key=lambda item: item["path"])
        return sorted(
            set(findings),
            key=lambda finding: (finding.path, finding.line, finding.change, finding.message),
        )

    def scan_config(self, kind: str, rel: str, lines: List[str]) -> None:
        """Read a configuration file with the reader its kind needs."""
        if kind == "requirements":
            scan_requirements_txt(self.facts, rel, lines)
        elif kind == "pyproject":
            scan_toml(self.facts, rel, lines, pipfile=False)
        elif kind == "pipfile":
            scan_toml(self.facts, rel, lines, pipfile=True)
        elif kind == "ini":
            scan_ini(self.facts, rel, lines)
        elif kind == "lock":
            scan_lock(self.facts, rel, lines)
        elif kind == "version-file":
            scan_python_version_file(self.facts, rel, lines)
        elif kind in ("ci", "docker"):
            scan_ci_or_dockerfile(self.facts, rel, lines)
        elif kind == "pyright":
            for number, raw in enumerate(lines, 1):
                scan_version_setting(self.facts, rel, number, raw)

    def scan_included_requirements(self, queue: List[Tuple[Path, List[str]]]) -> None:
        """Scan the files requirements files include with -r or -c, whatever their names."""
        done = {path for path, _ in queue}
        while queue:
            path, lines = queue.pop(0)
            for name in included_files(lines):
                included = Path(os.path.normpath(path.parent / name))
                if included in done:
                    continue
                done.add(included)
                if not self.inside(included):
                    continue
                included_lines = self.read_lines(included)
                if included_lines is not None:
                    scan_requirements_txt(self.facts, self.rel(included), included_lines)
                    queue.append((included, included_lines))

    def scan_source(self, path: Path, source: bytes, tree: ast.Module) -> List[Finding]:
        """The findings in a parsed file, or none when it is nested too deeply to scan."""
        scan = SourceScan(self.rel(path), source, tree)
        try:
            findings = scan.run()
        except RecursionError as error:
            # Code nested deeper than the scan can follow, such as a chain of a thousand
            # attributes: the file is reported as skipped, not scanned in part.
            self.skip(self.rel(path), f"RecursionError: {error}")
            return []
        self.own_exceptions.extend(
            f"{clipped(scan.rel)}:{line}" for line in scan.own_exception_lines
        )
        return findings

    def with_own_exception(self, finding: Finding) -> Finding:
        """A SAFE R2 finding, NEEDS-REVIEW in a project that uses PermitException as its own.

        The project's catches and its own exception must change together.
        """
        if finding.change != "R2" or finding.safety != SAFE or not self.own_exceptions:
            return finding
        message = (
            f"{finding.message}. But the project also uses it as its own exception, at "
            f"{self.own_exceptions[0]}: settle that first, then catch here what it becomes"
        )
        return finding._replace(safety=REVIEW, message=message)

    def config_kind(self, path: Path) -> Optional[str]:
        """Which configuration reader a file needs, or None when it is not one."""
        name = path.name
        parent = path.parent.name
        if re.match(r"(requirements|constraints).*\.(txt|in)$", name) or (
            parent == "requirements" and name.endswith((".txt", ".in"))
        ):
            return "requirements"
        if name == "pyproject.toml":
            return "pyproject"
        if name == "Pipfile":
            return "pipfile"
        if name in ("setup.cfg", "tox.ini", "mypy.ini", ".mypy.ini", "pytest.ini"):
            return "ini"
        if name in LOCK_FILES:
            return "lock"
        if name in (".python-version", "runtime.txt", ".tool-versions"):
            return "version-file"
        if name == "pyrightconfig.json":
            return "pyright"
        if (
            name in ("Dockerfile", "Containerfile")
            or name.startswith("Dockerfile.")
            or name.endswith(".Dockerfile")
        ):
            return "docker"
        workflow = parent == "workflows" and path.parent.parent.name == ".github"
        if (workflow and name.endswith((".yml", ".yaml"))) or name in CI_FILE_NAMES:
            return "ci"
        if parent == ".circleci" and name == "config.yml":
            return "ci"
        return None

    def requirement_findings(self) -> List[Finding]:
        """U1, V2 and V3 findings for the declared requirements."""
        findings: List[Finding] = []
        for requirement in self.facts.requirements:
            alternatives = parse_spec(requirement.spec) if requirement.spec != "@" else None
            where = (requirement.path, requirement.line)
            if requirement.name == "permit":
                findings.extend(self.permit_finding(requirement, alternatives))
            if alternatives is None:
                continue
            if requirement.name == "pydantic":
                findings.extend(self.pydantic_finding(requirement, alternatives))
                continue
            ranges = FLOORS.get(requirement.name)
            if ranges and not any(intersects(alternatives, low, high) for low, high in ranges):
                findings.append(
                    Finding(
                        *where,
                        "V3",
                        SAFE,
                        f"`{requirement.text}` is below permit 4's floor: raise it to "
                        f"{FLOOR_TEXT[requirement.name]}",
                    )
                )
        return findings

    def permit_finding(
        self, requirement: Requirement, alternatives: Optional[List[List[Bound]]]
    ) -> List[Finding]:
        """U1: a permit requirement that allows a release below 4, or no 4.x."""
        where = (requirement.path, requirement.line)
        if alternatives is None:
            message = f"`{requirement.text}`: make sure it resolves to permit>=4.0.0,<5"
            return [Finding(*where, "U1", REVIEW, message)]
        if not intersects(alternatives, (3,), None):
            message = (
                f"`{requirement.text}` holds permit 2.x: upgrade to 3.x first with the "
                "permit-python-3-migration skill, then run this one"
            )
            return [Finding(*where, "U1", REVIEW, message)]
        if intersects(alternatives, None, (4,)) or not intersects(alternatives, (4,), (5,)):
            message = f"`{requirement.text}`: change it to permit>=4.0.0,<5"
            return [Finding(*where, "U1", SAFE, message)]
        return []

    def pydantic_finding(
        self, requirement: Requirement, alternatives: List[List[Bound]]
    ) -> List[Finding]:
        """V2: a pydantic requirement that allows nothing from permit 4's floor up."""
        where = (requirement.path, requirement.line)
        if not intersects(alternatives, (2,), None):
            message = (
                f"`{requirement.text}` holds pydantic 1, which permit 4 does not run on: move the "
                "project to pydantic 2 first (its own pydantic 1 models can use pydantic.v1), or "
                "stay on permit>=3.2.0,<4"
            )
            return [Finding(*where, "V2", REVIEW, message)]
        if not any(intersects(alternatives, low, high) for low, high in FLOORS["pydantic"]):
            message = (
                f"`{requirement.text}` is below permit 4's floor: raise it to "
                f"{FLOOR_TEXT['pydantic']}"
            )
            return [Finding(*where, "V2", SAFE, message)]
        return []

    def summary(self) -> Dict[str, object]:
        """The facts the report prints before the findings."""

        def requirement_list(name: str) -> List[str]:
            return [
                f"{clipped(item.path)}:{item.line}: {item.text}"
                for item in self.facts.requirements
                if item.name == name
            ]

        return {
            "permit_requirements": requirement_list("permit"),
            "permit_locked": [
                f"{clipped(path)}:{line}: {version}"
                for path, line, version in self.facts.locked_permit
            ],
            "pydantic_requirements": requirement_list("pydantic"),
            "python_pins": [
                f"{clipped(path)}:{line}: {text}" for path, line, text in self.facts.python_pins
            ],
        }


def main(argv: Optional[List[str]] = None) -> int:
    """Scan a project and print what the upgrade touches; return the exit status."""
    parser = argparse.ArgumentParser(
        description="Find what a permit 3.x -> 4.0.0 upgrade touches in a project."
    )
    parser.add_argument(
        "path", nargs="?", default=".", help="project directory (default: the current directory)"
    )
    parser.add_argument("--json", action="store_true", help="print JSON instead of text")
    arguments = parser.parse_args(argv)
    root = Path(arguments.path)
    if not root.is_dir():
        parser.error(f"not a directory: {arguments.path}")

    project = Project(root.resolve())
    findings = project.scan()
    changes = {
        change: TITLES[change] for change in sorted({finding.change for finding in findings})
    }
    if arguments.json:
        report = {
            "root": str(project.root),
            "findings": [finding._asdict() for finding in findings],
            "changes": changes,
            "summary": project.summary(),
            "skipped": project.skipped,
        }
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
        return 0

    out: List[str] = []
    for key, value in project.summary().items():
        if isinstance(value, list):
            out.append(f"{key}:" + ("" if value else " none"))
            out.extend(f"  {item}" for item in value)
        else:
            out.append(f"{key}: {value}")
    out.append("")
    out.extend(
        f"{clipped(finding.path)}:{finding.line}: {finding.change} {finding.safety} "
        f"{finding.message}"
        for finding in findings
    )
    safe = sum(1 for finding in findings if finding.safety == SAFE)
    out.append(f"{len(findings)} findings: {safe} SAFE, {len(findings) - safe} NEEDS-REVIEW")
    out.extend(f"  {change}: {title} (references/changes.md)" for change, title in changes.items())
    out.extend(f"skipped {clipped(item['path'])}: {item['reason']}" for item in project.skipped)
    sys.stdout.write("\n".join(out) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
