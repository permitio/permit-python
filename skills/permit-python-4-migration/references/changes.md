# permit 3.x to 4.0.0: change catalogue

Every change a permit 3.x to 4.0.0 upgrade can touch, by stable ID. `scripts/scan.py` reports
sites with these IDs. Each entry says how to detect the change, the exact edit, and whether the
edit is **SAFE** (apply it as written) or **NEEDS-REVIEW** (the right edit depends on intent: show
the site to the user with the recommendation, and apply what they choose).

## Contents

- [U1. The permit requirement](#u1-the-permit-requirement)
- Dependencies: [V1. Python 3.11 or later](#v1-python-311-or-later) ·
  [V2. pydantic 2.10 or later](#v2-pydantic-210-or-later) ·
  [V3. Higher dependency floors](#v3-higher-dependency-floors)
- Removed APIs: [R1](#r1-the-flat-permitapi-methods-are-removed) ·
  [R2](#r2-permitexception-is-removed) · [R3](#r3-tenantsadd_user-is-removed) ·
  [R4](#r4-resource_instanceslist-no-longer-takes-detailed_key) ·
  [R5](#r5-the-json-log-setting-is-removed) · [R6](#r6-the-old-model-names-are-removed) ·
  [R7](#r7-other-names-no-longer-importable)
- pydantic 2 models: [M1](#m1-the-v1-model-methods-are-deprecated) ·
  [M2](#m2-subclasses-are-pydantic-2-models) ·
  [M3](#m3-invalid-input-raises-pydanticvalidationerror) ·
  [M4](#m4-what-a-validationerror-holds) ·
  [M5](#m5-async-methods-check-their-arguments-when-awaited) ·
  [M6](#m6-stricter-validation) · [M7](#m7-url-fields-hold-anyurl-not-str) ·
  [M8](#m8-email-configurations-are-root-models)
- [Other changes in 4.0](#other-changes-in-40) (usually no edit)
- [What the scan cannot see](#what-the-scan-cannot-see)

### U1. The permit requirement

- Detect: `permit` in requirements\*.txt, pyproject.toml (PEP 621, Poetry, dependency groups),
  setup.py, setup.cfg or Pipfile with a spec that allows 3.x or excludes 4.x; a lock file
  (poetry.lock, uv.lock, pdm.lock, Pipfile.lock, or a requirements file compiled by `pip-compile`
  or `uv pip compile`, recognised by its header or `# via` lines) that pins permit below 4.
- Edit: `permit>=4.0.0,<5`. Regenerate the lock file with the project's own tool (`uv lock`,
  `poetry lock`, `pipenv lock`, `pip-compile`, or the command in a compiled file's header); never
  edit a lock by hand. **SAFE.** A direct URL or unparsable spec is **NEEDS-REVIEW**. So is a
  spec that allows only 2.x, and a lock that pins 2.x: that project upgrades to 3.x first, with
  the permit-python-3-migration skill.

## Dependencies

### V1. Python 3.11 or later

permit 4.0.0 requires Python 3.11, as permit 3.1.0 and 3.2.0 do. On Python 3.10, pip quietly
keeps permit 3.0.1, which gets no fixes.

- Detect: `requires-python`, Poetry `python`, `python_requires`, classifiers, `.python-version`,
  `runtime.txt`, `.tool-versions`, `Dockerfile` `FROM python:3.x`, CI matrices (GitHub Actions,
  GitLab, CircleCI, Travis, Azure, Bitbucket, tox), mypy `python_version`, pyright
  `pythonVersion`, that allow or target Python 3.10 or older.
- Edit: raise the pin to 3.11 or later. **NEEDS-REVIEW**: it changes which Pythons the project
  supports and where it deploys. Settle it before any other edit (SKILL.md, step 1): if any
  place the project runs stays on 3.10, stop and use the stay-on-3.x path.

### V2. pydantic 2.10 or later

permit 4.0.0 requires `pydantic[email]>=2.10.0,<3` on Python 3.11 to 3.13 and
`pydantic[email]>=2.12.0,<3` on Python 3.14. It does not run on pydantic 1. Before 2.10.0, a URL
field holds pydantic-core's `Url` instead of an `AnyUrl`; pydantic supports Python 3.14 from
2.12.0.

- Detect: a pydantic requirement that allows no 2.x release, or none from 2.10.0 up.
- Edit for a pin on pydantic 1: **NEEDS-REVIEW**, and a stop (SKILL.md, step 1). Moving the
  project to pydantic 2 is its own change: its own pydantic 1 models can keep working on
  pydantic 2 by importing from `pydantic.v1`, or be migrated with pydantic's migration guide.
  On Python 3.14, `pydantic.v1` needs pydantic 2.13 or later.
- Edit for a pydantic 2 pin below the floor: raise it to `pydantic>=2.10.0,<3`, or
  `pydantic>=2.12.0,<3` where the project runs on Python 3.14. **SAFE.**

### V3. Higher dependency floors

| Package | permit 3.2.0 | permit 4.0.0 |
| --- | --- | --- |
| `aiohttp` | `>=3.14.5,<4` | `>=3.14.5,<4` |
| `dnspython` | `>=2.9.2,<3` | `>=2.9.2,<3` |
| `idna` | `>=3.19,<4` | `>=3.21,<4` |
| `loguru` | `>=0.8.0,<1` | `>=0.8.0,<1` |
| `multidict` | `>=7.2.1,<8` | `>=7.2.1,<8` |
| `typing-extensions` | `>=4.16.0,<5` | `>=4.16.0,<5` |
| `yarl` | `>=1.25.1,<2` | `>=1.25.1,<2` |

permit 4.0.0 raises the idna floor to `idna>=3.21,<4`, the release it is tested on. permit does
not import idna: yarl and email-validator install it. The other floors are permit 3.2.0's.

- Detect: a pin of one of these packages that allows no version at or above the 4.0.0 floor.
- Edit: raise the pin to the floor or later, within the same major. **SAFE.**

## Removed APIs

permit 3.x deprecated R1 to R5 with a `DeprecationWarning` that named the replacement. Warning
filters written for them, such as `ignore:permit\.api\.\w+\(\) is deprecated:DeprecationWarning`,
match nothing in 4.0: delete them once the code is migrated. The scan does not report them.

### R1. The flat permit.api methods are removed

The 21 flat methods on `permit.api` are gone from both clients: a call raises `AttributeError`.
`permit` below stands for the client, whatever the variable is called.

| Removed | Replacement | Keyword changes |
| --- | --- | --- |
| `permit.api.get_user()` | `permit.api.users.get()` | |
| `permit.api.get_role()` | `permit.api.roles.get()` | |
| `permit.api.get_tenant()` | `permit.api.tenants.get()` | |
| `permit.api.get_assigned_roles()` | `permit.api.users.get_assigned_roles()` | `user_key=` becomes `user=`, `tenant_key=` becomes `tenant=` |
| `permit.api.get_resource()` | `permit.api.resources.get()` | |
| `permit.api.list_roles()` | `permit.api.roles.list()` | |
| `permit.api.sync_user()` | `permit.api.users.sync()` | |
| `permit.api.delete_user()` | `permit.api.users.delete()` | |
| `permit.api.list_tenants()` | `permit.api.tenants.list()` | |
| `permit.api.create_tenant()` | `permit.api.tenants.create()` | `tenant=` becomes `tenant_data=` |
| `permit.api.update_tenant()` | `permit.api.tenants.update()` | `tenant=` becomes `tenant_data=` |
| `permit.api.delete_tenant()` | `permit.api.tenants.delete()` | |
| `permit.api.create_role()` | `permit.api.roles.create()` | `role=` becomes `role_data=` |
| `permit.api.update_role()` | `permit.api.roles.update()` | `role=` becomes `role_data=` |
| `permit.api.assign_role()` | `permit.api.users.assign_role()` | the three arguments become one: `{"user": u, "role": r, "tenant": t}` |
| `permit.api.unassign_role()` | `permit.api.users.unassign_role()` | the three arguments become one: `{"user": u, "role": r, "tenant": t}` |
| `permit.api.delete_role()` | `permit.api.roles.delete()` | |
| `permit.api.create_resource()` | `permit.api.resources.create()` | `resource=` becomes `resource_data=` |
| `permit.api.update_resource()` | `permit.api.resources.update()` | `resource=` becomes `resource_data=` |
| `permit.api.delete_resource()` | `permit.api.resources.delete()` | |
| `permit.api.elements_login_as()` | `permit.elements.login_as()` | |

Positional arguments keep their order, and each replacement sends the request the flat method
sent and returns what it returned.

- Detect: `<client>.api.<method>(`, `<handle>.<method>(` where `handle = client.api`, and
  `<name>.<method>(` on an untraced name ending in `api` in a file that imports permit.
- Edit: the replacement, with keyword renames. **SAFE** when the receiver is traced to a permit
  client and there is no `*args` / `**kwargs`; for assign_role() and unassign_role(), when all
  three arguments are there to build the assignment from. **NEEDS-REVIEW** when the receiver is
  not traced (it may be another library's `.api`). The scan follows Python's scoping: a
  parameter, local, loop or comprehension variable is not the module-level client of the same
  name, and a name also bound to something other than a permit client is not traced.

### R2. PermitException is removed

`PermitException` is gone from `permit` and `permit.exceptions`. `PermitConnectionError`, the only
exception the SDK raised that was a `PermitException`, now derives from `PermitError` directly.

- Detect: `PermitException` imported from, or read as an attribute of, `permit` or
  `permit.exceptions`, or used after a star import of either.
- Edit, where the project only catches it (in `except`, `isinstance()`, `issubclass()`,
  `pytest.raises()` or `assertRaises()`: directly, in a tuple, or through a name that holds
  either): `PermitConnectionError`, in the import and every use. It catches what
  `PermitException` caught. **SAFE.** Don't use `PermitError` for this edit: it also catches the
  API errors (`PermitApiError`, `PermitNotFoundError`, `PermitAlreadyExistsError`,
  `PermitValidationError`) and the context errors (`PermitContextError`,
  `PermitContextChangeError`), so a handler that retries on a connection error would also retry
  a 404 or a request the API rejected as invalid. Use it only where the code means every SDK
  error. A `PermitException` that 3.x pickled can't be unpickled; a pickled
  `PermitConnectionError` can.
- Where the project raises it, builds it, subclasses it or passes it on, it is the project's own
  exception, and `PermitConnectionError` is no drop-in: it takes one message argument, so
  `raise PermitException()`, or a subclass raised with no argument or several, raises
  `TypeError`; and a handler that retries on a connection error would retry the project's error
  too. Edit: derive the project's exception from `PermitError`, as 3.x's `PermitException` did,
  and catch it by its own name, or `PermitError`, where the project caught `PermitException`:
  `except PermitConnectionError` doesn't catch it. **NEEDS-REVIEW.** So is every other R2 site
  in such a project, since its catches and its exception change together; an import the file
  doesn't use, which another module may import from it; and a name that a later star import may
  rebind.

### R3. tenants.add_user() is removed

`permit.api.tenants.add_user()`, an alias of `create_user()`, is gone from both clients.

- Detect: `<client>.api.tenants.add_user(`.
- Edit: `create_user()`, with the same arguments. It sends the same request and returns the same
  `UserRead`. **SAFE** when the receiver is traced to a permit client, **NEEDS-REVIEW**
  otherwise.

### R4. resource_instances.list() no longer takes detailed_key

`permit.api.resource_instances.list()` has no `detailed_key` argument, and its `search_key` is
keyword-only. Passing `detailed_key`, even as `None`, or a fifth positional argument raises
pydantic's `ValidationError` before anything is sent.

- Detect: `<client>.api.resource_instances.list(` with `detailed_key=`, or with five or more
  positional arguments.
- Edit for `detailed_key=None` or `detailed_key=False`: drop the argument. Without it, `list()`
  returns the instances without details, as `False` asked. **SAFE.**
- Edit for `detailed_key=True`, a value only known at runtime, or positional arguments: call
  `list_detailed()` where details are wanted, with the same filters as keyword arguments. It
  returns one page, `PaginatedResultResourceInstanceDetailedRead`: the instances are in `.data`,
  each with its `relationships`, and the total is in `.total_count`. Its `search_key` matches a
  key or id exactly, where `list()`'s also matches part of a key. Pass `search_key` by keyword.
  **NEEDS-REVIEW.**

### R5. The json log setting is removed

The `json` key of the `log` settings, `LoggerConfig.log_as_json`, is gone. The SDK never applied
it. A client created with it no longer warns: the setting is ignored. Reading `log_as_json`
raises `AttributeError`.

- Detect: a `"json"` or `"log_as_json"` key in a `log={...}` dict passed to `Permit`,
  `permit.sync.Permit` or `PermitConfig`; `json=` or `log_as_json=` passed to `LoggerConfig`; a
  read of `.log_as_json` in a file that imports permit.
- Edit for the setting: remove it. **SAFE.** For JSON logs, replace loguru's default sink:
  `logger.remove()` then `logger.add(sys.stderr, serialize=True)`. Added next to the default
  sink, it prints every record a second time.
- Edit for a read: drop the code that depends on it. **NEEDS-REVIEW.**

### R6. The old model names are removed

The model names the API schema replaced are gone from `permit` and `permit.api.models`. permit
3.x kept them without a warning.

| Removed | Use instead | Safety |
| --- | --- | --- |
| `DataGeneratorLibSchemasSchemaOpalDataConditionSetData`, `PermitBackendSchemasSchemaOpalDataConditionSetData` from `permit`, `permit.api.models` | `ConditionSetData`, the same class | SAFE |
| `DataGeneratorLibSchemasSchemaOpalDataResourceInstanceAttributeData`, `PermitBackendSchemasSchemaOpalDataResourceInstanceAttributeData` from `permit`, `permit.api.models` | `ResourceInstanceAttributeData`, the same class | SAFE |
| `DataGeneratorLibSchemasSchemaOpalDataRoleData`, `PermitBackendSchemasSchemaOpalDataRoleData` from `permit`, `permit.api.models` | `RoleData`, the same class | SAFE |
| `DataGeneratorLibSchemasSchemaOpalDataTenantData`, `PermitBackendSchemasSchemaOpalDataTenantData` from `permit`, `permit.api.models` | `TenantData`, the same class | SAFE |
| `DataGeneratorLibSchemasSchemaOpalDataUserData`, `PermitBackendSchemasSchemaOpalDataUserData` from `permit`, `permit.api.models` | `UserData`, the same class | SAFE |
| `PaginatedResultAccessRequestRead` from `permit`, `permit.api.models` | `PaginatedResultAccessRequestList`, whose items are `AccessRequestList`, not `AccessRequestRead` | NEEDS-REVIEW |

- Detect: an import of one of these names, or a read of it as an attribute of `permit` or
  `permit.api.models`.
- Edit: the name in the table. An `isinstance` check against a new OPAL name matches what the old
  name matched. No SDK method returned `PaginatedResultAccessRequestRead`: check what the code
  builds with it before renaming.

### R7. Other names no longer importable

| Name | Use instead | Safety |
| --- | --- | --- |
| `pydantic_version` from `permit.utils`; `PYDANTIC_VERSION` from `permit.utils.pydantic_version` | `pydantic.VERSION`, a string: `PYDANTIC_VERSION` was a tuple of ints parsed from it. permit 4 always runs on pydantic 2, so a branch for pydantic 1 can go | NEEDS-REVIEW |
| `deprecated` from `permit.api` | import each name it held from its own module | NEEDS-REVIEW |
| `SyncDeprecatedApi` from `permit.api.sync_api_client` | none: it went with the flat methods (R1) | NEEDS-REVIEW |
| `BaseModel`, `Extra` from `permit`, `permit.api.models` | `pydantic.v1`, to keep the project's models as they are (on Python 3.14, with pydantic 2.13 or later); or `pydantic`, to make them pydantic 2 models | NEEDS-REVIEW |
| `deprecation` from `permit.utils`; `deprecated` from `permit.utils.deprecation` | `typing_extensions.deprecated`, or `warnings.deprecated` on Python 3.13 and later, which type checkers also read | NEEDS-REVIEW |
| `TData` from `permit.api.base` | the project's own `TypeVar`, such as `TypeVar("TData", bound=pydantic.BaseModel)` | NEEDS-REVIEW |
| `PERMIT_MODULE` from `permit.logger` | the string `"permit"`, the value it held | SAFE |

A name imported from `permit.api.deprecated` is **SAFE** to import from the module that defines
it: `BasePermitApi` from `permit.api.base`, `ElementsApi` and `EmbeddedLoginRequestOutput` from
`permit.api.elements`, `ResourcesApi` from `permit.api.resources`, `RolesApi` from
`permit.api.roles`, `TenantsApi` from `permit.api.tenants`, `UsersApi` from `permit.api.users`,
`PermitConfig` from `permit`. `DeprecatedApi` itself has no replacement: **NEEDS-REVIEW**.

`AnyUrl`, `EmailStr`, `Field`, `conint` and `constr` can still be imported from `permit` and
`permit.api.models`, but they are pydantic 2's now, not `pydantic.v1`'s. Import them from
`pydantic`, or from `pydantic.v1` in the project's own pydantic v1 models (on Python 3.14,
with pydantic 2.13 or later). **NEEDS-REVIEW.**

- Detect: an import of one of these names, a read of it as an attribute, or an import of the
  module.
- Edit: as the table says.

## pydantic 2 models

In permit 3.x the SDK's models were pydantic v1 models: with pydantic 2 installed, they came from
`pydantic.v1`. In 4.0 they are pydantic 2 models, and the API methods check their arguments with
pydantic 2's `validate_call`. 3.x could not warn about these changes. The requests the SDK sends
are the same.

### M1. The v1 model methods are deprecated

pydantic v1's method names still work on the SDK's models, but pydantic warns at each call with
`PydanticDeprecatedSince20`, a `DeprecationWarning`, and type checkers report them as deprecated.
pydantic 3 removes them. The fields in `Model.__fields__` are pydantic 2's `FieldInfo`, though,
which has no `required`, `outer_type_` or `type_`: reading one raises `AttributeError`.

| pydantic v1 | pydantic 2 |
| --- | --- |
| `.dict(...)` | `.model_dump(...)` |
| `.json(...)` | `.model_dump_json(...)` |
| `Model.parse_obj(data)` | `Model.model_validate(data)` |
| `Model.parse_raw(text)` | `Model.model_validate_json(text)` |
| `.copy(update=..., deep=...)` | `.model_copy(update=..., deep=...)` |
| `Model.construct(...)` | `Model.model_construct(...)` |
| `Model.schema()` | `Model.model_json_schema()` |
| `Model.__fields__` | `Model.model_fields` |
| `field.required` | `field.is_required()` |
| `field.outer_type_`, `field.type_` | `field.annotation` |
| `.__fields_set__` | `.model_fields_set` |
| `pydantic.v1.parse_obj_as(T, data)` | `pydantic.TypeAdapter(T).validate_python(data)` |

The JSON text differs from 3.x's under either name: it has no spaces, and a UTC time ends with
`Z`, not `+00:00`. Tests that compare JSON text need updating.

- Detect: these methods on an SDK model class imported from permit, on a value built from one,
  on the result of a permit API call, or on a name annotated with an SDK model
  (`user: UserRead`, `Optional[UserRead]`); `parse_obj_as()` given an SDK model; the
  `pydantic.v1.mypy` plugin in mypy's settings. The names permit exports that are not models
  are left alone: `User` and `Resource` (a dict or a str), `Context` (a dict), the exceptions,
  the enums, and the names from typing and pydantic.
- Edit: the rename in the table. **SAFE** when only keywords both versions share are passed
  (`include`, `exclude`, `by_alias`, `exclude_unset`, `exclude_defaults`, `exclude_none`, and
  `indent` for JSON; `update`, `deep` for copy; field values for construct). **NEEDS-REVIEW**
  otherwise; for `.copy()` on an API call's result, which can be a list; for `__fields__`,
  whose values are `FieldInfo` now; for `parse_obj_as()`; and for the mypy plugin, which the
  SDK's models no longer need but the project's own pydantic v1 models may.

### M2. Subclasses are pydantic 2 models

A subclass of an SDK model is a pydantic 2 model. A validator imported from `pydantic.v1`,
`@validator` or `@root_validator`, a `Config` class derived from `pydantic.v1.BaseConfig`, and a
`pydantic.v1.Field(...)` as a field's default or in its annotation, such as
`Annotated[str, Field(alias="nickname")]`, are refused: defining the class raises `TypeError`, which
lists each of them (pydantic 2 would skip the validator silently, take every pydantic 1 default from
the `Config`, such as `extra='ignore'`, over the SDK model's settings, take the `Field` default as
the value itself, and ignore the `Field` in an annotation, each without its constraints or alias).
A `Field` in an annotation that pydantic can resolve only later, when the model is rebuilt, such as
one that names a class defined further down, is not found.
`@validator` and `@root_validator` imported from `pydantic`, and a plain `class Config:`, still
work, but pydantic warns with `PydanticDeprecatedSince20` when the class is defined; a
`@root_validator` without `pre=True` or `skip_on_failure=True` raises `PydanticUserError`, and the
keys of a `Config` that pydantic 2 renamed, such as `orm_mode`, are ignored with a `UserWarning`.
The SDK applies a subclass's serializers to the requests it sends, but not one with
`when_used="json"`: it dumps the model in pydantic's Python mode.

- Detect: in a class whose base is an SDK model imported from permit, directly or through other
  classes the file defines, a `class Config:` (with or without a base), a method decorated with `validator` or `root_validator` from `pydantic`
  or `pydantic.v1`, and a `pydantic.v1.Field(...)` as a field's default or in its annotation.
- Edit: `model_config = ConfigDict(...)` with the same settings, under their pydantic 2 names
  (`allow_mutation = False` is `frozen=True`, `orm_mode` is `from_attributes`);
  `@field_validator` (a classmethod taking `(cls, value)` or `(cls, value, info)`) for
  `@validator`; `@model_validator(mode="before")` or `mode="after"` for `@root_validator`;
  `pydantic.Field` for `pydantic.v1.Field`. A subclass keeps the SDK model's settings unless its
  `model_config` sets them. **NEEDS-REVIEW.**

### M3. Invalid input raises pydantic.ValidationError

Invalid input to an SDK model or API method raises `pydantic.ValidationError`. With pydantic 2
installed, permit 3.x raised `pydantic.v1.ValidationError`, a different class, so
`except pydantic.v1.ValidationError` no longer catches it. Code that catches both classes keeps
working.

- Detect: `pydantic.v1.ValidationError` (or `pydantic.v1.error_wrappers.ValidationError`) in a
  file that imports permit.
- Edit: catch `pydantic.ValidationError`. Keep `pydantic.v1.ValidationError` only where the same
  code also validates the project's own pydantic v1 models. `permit.ValidationError` is not the
  exception: it is an API model with the same name. **NEEDS-REVIEW.**

### M4. What a ValidationError holds

The error is pydantic 2's. Its message has one entry per error, with its type and, for most types, a
link, and doesn't repeat the refused value; the reason for a refused email address is
"value is not a valid email address", as in 3.x. The entries of `errors()` have pydantic 2's keys
and values (`type`, `loc`, `msg` and `input`, `url` for most types, and `ctx` for some), such as
`string_type` where pydantic 1 had `type_error.str`. The `input` of every entry is `"<hidden>"`, not
what was given, for an error the SDK raises: from building a model, its `model_validate` methods, an
API method's arguments or an answer the SDK parses, and the error isn't chained to one that holds
the input. An error from the project's own validator of an SDK model (a `pydantic.TypeAdapter`, a
model with an SDK model as a field, a framework that validates a request as one) has pydantic's
`input`, and pydantic's reason for an email address, which can quote part of it. For an API method,
`loc` gives a positional argument as its index, `1` for the first argument after `self`, and the
error's `title`, which starts its message, is the class and method, such as `UsersApi.get`; 3.x
gave the method's name, such as `Get`.

- Detect: the scan does not report M4. Search for code that parses a `ValidationError`'s message,
  reads `errors()`, or logs or returns `errors()` or `json()`.
- Edit: match on `type` and `loc`, not on the message. Before logging or returning the errors
  of the project's own validator, leave the input out: `error.errors(include_input=False)` or
  `error.json(include_input=False)`. **NEEDS-REVIEW.**

### M5. Async methods check their arguments when awaited

An async API method checks its arguments when its coroutine runs, not when it is called. In 3.x,
`coro = permit.api.users.get(object())` raised `ValidationError` at once; in 4.0, `await coro`
raises. The blocking client still raises at the call. The async API methods are coroutine
functions now, so `unittest.mock.patch()` and `create_autospec()` replace one with an
`AsyncMock`, where 3.x gave a `MagicMock`: a test that sets its `return_value` to an awaitable,
such as a `Future`, or its `side_effect` to a plain function that returns a coroutine, gets that
awaitable from `await`.

- Detect: the scan does not report M5. Look for SDK coroutines created in one place and awaited
  in another (`asyncio.gather()`, `asyncio.create_task()`) inside a `try` that expects
  `ValidationError` at the call, and for tests that patch an SDK method with such a
  `return_value` or `side_effect`.
- Edit: handle `ValidationError` where the coroutine is awaited. In such a test, set
  `return_value` to the value itself, or `side_effect` to an `async def` function.
  **NEEDS-REVIEW.**

### M6. Stricter validation

pydantic 2 refuses input that pydantic 1 converted. Each of these worked in 3.x and raises
`ValidationError` in 4.0: a bool for a string field (`UserCreate(key=True)`); a float with a
fraction for an int field (`per_page=10.5`); a model of another class where an SDK model is
expected (`permit.api.users.create(user)` with a `UserRead`); a list of pairs for a dict field;
a key that ends in a newline. `users.sync()` with a dict raises it too when the dict's only
invalid values are of these kinds: a bool for a string field, or a list of pairs or a model of
another class for `attributes` or a role assignment. A dict with another invalid value is handled
as in 3.x, and sent as it is if its `key` is valid. Numbers for string fields are still accepted:
`UserCreate(key=123)` has the key `"123"`. pydantic 2 also accepts two inputs that 3.x refused: an
`Enum` member for a string field, taken as its value, and a date without a time, such as
`2024-01-02`, for a `datetime` field, taken as midnight with no time zone.

- Detect: the scan does not report M6. The project's tests find these when they reach them.
- Edit: pass what the field declares: `str()` for a string field, `round()` or `int()` for an
  int field, a dict for a dict field, the key without the newline. Where a method takes a model,
  pass that model, or a dict of its fields such as
  `user.model_dump(include={"key", "email", "first_name", "last_name", "attributes"})`.
  **NEEDS-REVIEW**: `round()` and `int()` differ, and a model's read-only fields must not be
  sent.

### M7. URL fields hold AnyUrl, not str

The URL fields of the SDK's models hold pydantic 2's `AnyUrl`, which is not a `str`. A URL with
no path gets a `/` path: `https://docs.permit.io` reads as `https://docs.permit.io/`. The fields
are `support_link` of `ErrorDetails`, `redirect_to` of `EmailTemplateRead` and
`EmailTemplateUpdate`, `domain` of `MailgunEmailConfigurationCreate` and
`MailgunEmailConfigurationRead`, and `backend_tier` of `PDPContext`. The message of a
`PermitApiDetailedError` ends with the support link, with the `/`; its `support_link` property is
still a `str`.

- Detect: the scan does not report M7. Search for these field names.
- Edit: `str(field)`, and expect the `/`. **NEEDS-REVIEW.**

### M8. Email configurations are root models

`EmailConfigurationCreate` and `EmailConfigurationRead` are pydantic 2 `RootModel`s. The
configuration they hold is `.root`, not `.__root__`, and one is built from the configuration
itself, not with `__root__=`.

- Detect: `.__root__` on an SDK model or API result; `__root__=` passed to either class.
- Edit: `.root` for a read. **SAFE.** For `__root__=`, pass the configuration itself.
  **NEEDS-REVIEW.**

## Other changes in 4.0

No edit unless the project relies on the old behaviour, but tests that pinned the old results
may change:

- permit 4.0.0 sends the same requests as 3.2.0: the same method, path, query and body.
- In a 422 error's details, a `loc` item that is a number stays an `int` (3.x gave `"0"`).
- An aware `datetime` field's `tzinfo` is pydantic's `TzInfo`, not `datetime.timezone`: `==`
  and arithmetic work as before, but `value.tzinfo is timezone.utc` is `False`.
- `MonthlyUsage.monthly_tenants` accepts repeated items.
- A model passed to a method is passed on as it is; pydantic 1 copied it.
- A model with a field set, after it was validated, to a value of another type is dumped and
  sent as it is, as in 3.x. The SDK's models turn off pydantic 2's warning for that, which
  repeats the value: `model_dump(warnings=True)` asks for it.
- `==` between an SDK model and a dict, or a model of another class, is `False`; pydantic 1
  compared the `.dict()` of each side. Compare `model_dump()` output instead:
  `assert removal == expected` becomes
  `assert removal.model_dump() == expected.model_dump()`.
- An SDK model is a `pydantic.BaseModel`, not a `pydantic.v1.BaseModel`:
  `isinstance(value, pydantic.v1.BaseModel)` is `False` for it. Check `pydantic.BaseModel`
  instead, and call `model_dump()` where the code called `.dict()`.
- `PermitConnectionError` derives from `PermitError` directly (R2). Timeouts still raise an
  error that is both a `PermitConnectionError` and an `asyncio.TimeoutError`.
- If a call's coroutine on the blocking client, `permit.sync`, raises `SystemExit` or
  `KeyboardInterrupt` on the client's event loop, the calling thread gets it, and the client's
  next call works; in 3.x the call kept waiting. Ctrl+C during a blocking call cancels the
  call's coroutine on the event loop.

## What the scan cannot see

- Clients passed in from other modules: an untraced receiver makes R1, R3 and R4 NEEDS-REVIEW,
  and M1 unreported. Run the tests with deprecation warnings as errors (SKILL.md, step 6): a
  removed method fails with `AttributeError`, and a v1 method warns.
- M4 to M7: what a `ValidationError` holds, when async methods validate, the stricter
  validation, and the URL fields. The tests find M5 and M6; search for M4 and M7.
- `==` between an SDK model and a dict or a model of another class, and
  `isinstance(..., pydantic.v1.BaseModel)` ("Other changes in 4.0"): the scan cannot tell an
  SDK model from another value. The tests find the asserts; search application code for such
  comparisons and for `pydantic.v1.BaseModel`.
- A `log` setting built elsewhere, such as `log=dict(json=True)` or a dict passed in (R5).
- Code in other modules: the scan reads each file alone. A subclass of an SDK model, or of
  `PermitException`, imported from another module of the project is not followed (M2, R2).
- pydantic floors for a particular Python (V2): the scan checks pydantic pins against 2.10.0.
  On Python 3.14 the floor is 2.12.0; check pins for it by hand.
- Warning filters written for 3.x's deprecations, in pytest's configuration, `PYTHONWARNINGS`,
  CI files or code: they match nothing in 4.0.
