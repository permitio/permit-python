# Upgrading from permit 3.x to 4.0.0

permit 4.0.0 is a major release. It removes what permit 3.x deprecated, and its models are
pydantic 2 models: it requires pydantic 2.10 or later and no longer runs on pydantic 1. It sends
the same requests as permit 3.2.0. Most projects need only the dependency changes and the
replacements that 3.x's deprecation warnings already named. This guide lists every breaking
change, who it affects, and what to do. To upgrade from 2.x, follow
[Upgrading from permit 2.x to 3.0.0](#upgrading-from-permit-2x-to-300) below first.

Each change has an ID (V1, R2, M3, ...). The same IDs are used by the
[permit-python-4-migration skill](https://github.com/permitio/permit-python/tree/main/skills/permit-python-4-migration),
which can do the upgrade for you with an AI agent: see
[Migrate to 4.0 with an AI agent](#migrate-to-40-with-an-ai-agent).

- [Who must act for 4.0](#who-must-act-for-40)
- [Before you upgrade to 4.0](#before-you-upgrade-to-40)
- [Dependencies](#dependencies): V1-V3
- [Removed APIs](#removed-apis): R1-R7
- [pydantic 2 models](#pydantic-2-models): M1-M8
- [Other changes in 4.0](#other-changes-in-40)
- [Staying on 3.x for now](#staying-on-3x-for-now)
- [Migrate to 4.0 with an AI agent](#migrate-to-40-with-an-ai-agent)

## Who must act for 4.0

Everyone who upgrades needs:

- **Python 3.11 or later** (V1), as permit 3.1.0 and later already did.
- **pydantic 2.10 or later** (V2): `pydantic>=2.10.0,<3` on Python 3.11 to 3.13, and
  `pydantic>=2.12.0,<3` on 3.14. pydantic 1 is not supported.
- **idna 3.21 or later** (V3). The other dependency floors are permit 3.2.0's.

Code changes are needed only if you:

- call a method or use a setting that permit 3.x deprecated: the flat `permit.api` methods (R1),
  `PermitException` (R2), `tenants.add_user()` (R3), the `detailed_key` argument (R4) or the
  `json` log setting (R5). permit 3.x warned at each of them with a `DeprecationWarning` that
  named the replacement;
- import a model name the API schema replaced (R6), or another name 4.0 removed, such as
  `permit.utils.pydantic_version`, anything from `permit.api.deprecated`, or `BaseModel` or
  `Extra` from `permit` (R7);
- call pydantic v1 methods such as `.dict()` on the SDK's models (M1), subclass them (M2), or
  catch `pydantic.v1.ValidationError` around SDK calls (M3);
- read, log or return the content of a `ValidationError` (M4);
- create an SDK coroutine and await it later, and rely on an invalid argument raising at the
  call (M5);
- pass a bool for a string field, a float with a fraction for an int field, a model of another
  class, a list of pairs for a dict, or a key that ends in a newline (M6);
- use a URL field of an SDK model as a `str` (M7), or `.__root__` of an email configuration
  (M8).

## Before you upgrade to 4.0

- [ ] Every place the project runs uses Python 3.11 or later: `requires-python`, Docker images,
      CI matrices, `.python-version` (V1).
- [ ] The project runs on pydantic 2, and no pin holds pydantic below 2.10.0, or below 2.12.0
      on Python 3.14 (V2).
- [ ] No pin holds idna below 3.21 (V3).
- [ ] On permit 3.2.0, your tests pass with deprecation warnings as errors,
      `python -m pytest -W error::DeprecationWarning`, so no deprecated call is left (R1-R5)
      but two that 3.x does not warn about: `detailed_key=None` (R4) and a read of
      `log_as_json` (R5). The old model names (R6) and the changes M1 to M8 have no warning in
      3.x either.
- [ ] Optional: list what the upgrade touches with the scanner. It is read-only, needs only the
      standard library and runs on Python 3.8+. It ships with the migration skill, not with the
      permit package: install the skill first (see
      [Migrate to 4.0 with an AI agent](#migrate-to-40-with-an-ai-agent)), then run
      `python3 .claude/skills/permit-python-4-migration/scripts/scan.py .` from your project's
      root.
- [ ] Change the requirement (U1), reinstall, and run your tests, with warnings as errors, and
      your type checker.

### U1. The permit requirement

```diff
- permit>=3.0.0,<4
+ permit>=4.0.0,<5
```

Then regenerate your lock file (`uv lock`, `poetry lock`, `pipenv lock`, `pip-compile`). A
requirements file compiled by `pip-compile` or `uv pip compile` is a lock too: regenerate it
rather than editing it.

## Dependencies

### V1. Python 3.11 or later

- **What changed:** permit 4.0.0 requires Python 3.11, as permit 3.1.0 and 3.2.0 do. CI tests it
  on Python 3.11 to 3.14.
- **Who is affected:** projects on permit 3.0.x and Python 3.10. On Python 3.10, pip quietly
  keeps permit 3.0.1, which gets no fixes.
- **What to do:** move to Python 3.11 or later.

```diff
  [project]
- requires-python = ">=3.10"
+ requires-python = ">=3.11"
```

### V2. pydantic 2.10 or later

- **What changed:** permit 4.0.0 requires `pydantic[email]>=2.10.0,<3` on Python 3.11 to 3.13,
  and `pydantic[email]>=2.12.0,<3` on Python 3.14. permit 3.x also ran on pydantic 1. The floors
  are the lowest releases the SDK's tests pass on: before 2.10.0, a URL field holds
  pydantic-core's `Url` instead of an `AnyUrl`, and pydantic supports Python 3.14 from 2.12.0.
  `<3` stops at the next major, as every other requirement does.
- **Who is affected:** projects on pydantic 1, which can't install permit 4.0.0, and projects
  whose pydantic pin allows nothing from these floors up.
- **What to do:** move to pydantic 2.10 or later. Your own pydantic 1 models can keep working
  on pydantic 2 through its `pydantic.v1` copy: import `BaseModel` and the rest from
  `pydantic.v1` in them, or migrate them with pydantic's migration guide. On Python 3.14,
  `pydantic.v1` needs pydantic 2.13 or later: 2.12 warns that it isn't compatible.

```diff
- pydantic>=1.10.18,<2
+ pydantic>=2.10.0,<3
```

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

- **What changed:** permit 4.0.0 raises the idna floor to `idna>=3.21,<4`, the release it is
  tested on. permit does not import idna: yarl and email-validator install it. The other floors
  are permit 3.2.0's; pydantic's is V2.
- **Who is affected:** projects whose idna pin allows nothing from 3.21 up. They don't get
  permit 4.0.0.
- **What to do:** raise the pin.

```diff
- idna==3.19
+ idna>=3.21,<4
```

## Removed APIs

permit 3.x deprecated R1 to R5 with a `DeprecationWarning` that named the replacement, and R6
without a warning. permit 4.0.0 removes them. The warning filters 3.x documented for them, such
as `ignore:permit\.api\.\w+\(\) is deprecated:DeprecationWarning`, match nothing in 4.0: delete
them once the code is migrated.

### R1. The flat permit.api methods are removed

- **What changed:** the 21 flat methods on `permit.api`, such as `permit.api.get_user()`, are
  gone from both clients. Calling one raises
  `AttributeError: 'PermitApiClient' object has no attribute 'get_user'`
  (`'SyncPermitApiClient'` on the blocking client), and type checkers report it.
- **Who is affected:** code that calls them. permit 3.x warned at each call:
  "permit.api.get_user() is deprecated and will be removed in permit 4.0; use
  permit.api.users.get() instead."
- **What to do:** call the replacement. Positional arguments keep their order, and each
  replacement sends the request the flat method sent and returns what it returned. `permit`
  below stands for your client.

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
| `permit.api.assign_role()` | `permit.api.users.assign_role()` | the three arguments become one assignment (below) |
| `permit.api.unassign_role()` | `permit.api.users.unassign_role()` | the three arguments become one assignment (below) |
| `permit.api.delete_role()` | `permit.api.roles.delete()` | |
| `permit.api.create_resource()` | `permit.api.resources.create()` | `resource=` becomes `resource_data=` |
| `permit.api.update_resource()` | `permit.api.resources.update()` | `resource=` becomes `resource_data=` |
| `permit.api.delete_resource()` | `permit.api.resources.delete()` | |
| `permit.api.elements_login_as()` | `permit.elements.login_as()` | |

```diff
- user = await permit.api.get_user("user-1")
- await permit.api.assign_role("user-1", "editor", "default")
+ user = await permit.api.users.get("user-1")
+ await permit.api.users.assign_role({"user": "user-1", "role": "editor", "tenant": "default"})
```

### R2. PermitException is removed

- **What changed:** `PermitException` is gone from `permit` and `permit.exceptions`.
  `PermitConnectionError`, the only exception the SDK raised that was a `PermitException`, now
  derives from `PermitError` directly. Importing `PermitException` raises `ImportError`, and
  reading `permit.PermitException` raises `AttributeError`. A star import of `permit` or
  `permit.exceptions` no longer binds it, so after one, an `except PermitException:` clause
  raises `NameError` when an exception reaches it. A `PermitException` that 3.x pickled can't be
  unpickled; a pickled `PermitConnectionError` can.
- **Who is affected:** code that imports or catches it, and code that raises it or derives its
  own exception from it. permit 3.x warned: "PermitException is deprecated and will be removed
  in permit 4.0; catch PermitConnectionError instead (in 4.0 it becomes a PermitError)."
- **What to do:** catch `PermitConnectionError`, which catches what `PermitException` caught.
  `except PermitError` catches more: the API errors (`PermitApiError`, `PermitNotFoundError`,
  `PermitAlreadyExistsError`, `PermitValidationError`) and the context errors
  (`PermitContextError`, `PermitContextChangeError`) too. A handler that retries on a connection
  error would, moved to `PermitError`, also retry a 404 or a request the API rejected as invalid.
  Use `PermitError` only where the code means every error the SDK raises.

  Where your code raises `PermitException`, or derives its own exception from it, don't use
  `PermitConnectionError` there: it takes one message argument, so `raise PermitException()`
  would raise `TypeError`, and a handler that retries on a connection error would retry your
  error too. Derive your exception from `PermitError`, as 3.x's `PermitException` did, and catch
  it by its own name, or `PermitError`, where you caught `PermitException`:
  `except PermitConnectionError` doesn't catch it.

```diff
- from permit import PermitException
+ from permit import PermitConnectionError

  try:
      allowed = await permit.check("user-1", "read", "document")
- except PermitException:
+ except PermitConnectionError:
      allowed = False
```

### R3. tenants.add_user() is removed

- **What changed:** `permit.api.tenants.add_user()`, an alias of `create_user()` that 3.1.0
  added and deprecated, is gone from both clients. Calling it raises `AttributeError`.
- **Who is affected:** code that calls it.
- **What to do:** call `create_user()`. It takes the same arguments, sends the same request and
  returns the same `UserRead`.

```diff
- user = await permit.api.tenants.add_user("acme", {"key": "alice"})
+ user = await permit.api.tenants.create_user("acme", {"key": "alice"})
```

### R4. resource_instances.list() no longer takes detailed_key

- **What changed:** `permit.api.resource_instances.list()` has no `detailed_key` argument, and
  its `search_key` is keyword-only. Passing `detailed_key`, even as `None`, raises pydantic's
  `ValidationError` (`unexpected_keyword_argument`) before anything is sent. So does a fifth
  positional argument, which only `detailed_key` could be (`unexpected_positional_argument`).
- **Who is affected:** code that passes `detailed_key`. permit 3.x warned when it was `True` or
  `False`.
- **What to do:**
    - With `detailed_key=None` or `False`, drop the argument. `list()` sent nothing for `None`,
      and without the argument it returns the instances without details, as `False` asked.
    - With `detailed_key=True`, call `list_detailed()`. It takes the same filters, as keyword
      arguments, and returns one page, `PaginatedResultResourceInstanceDetailedRead`: the
      instances are in `.data`, each with its `relationships`, and the total is in
      `.total_count`. Its `search_key` matches a key or id exactly, where `list()`'s also
      matches part of a key. See
      [Detailed lists](https://github.com/permitio/permit-python#detailed-lists) in the README.
    - Pass `search_key` by keyword.

```diff
- instances = await permit.api.resource_instances.list(resource_key="document", detailed_key=True)
+ instances = (await permit.api.resource_instances.list_detailed(resource_key="document")).data
```

### R5. The json log setting is removed

- **What changed:** the `json` key of the `log` settings, `LoggerConfig.log_as_json`, is gone.
  The SDK never applied it. A client created with it no longer warns: the setting is ignored, as
  any setting the SDK doesn't define is. Reading `log_as_json` raises `AttributeError`.
- **Who is affected:** code that sets or reads it. permit 3.x warned at the line that created
  the client: "log.log_as_json (json) is deprecated and will be removed in permit 4.0. ..."
- **What to do:** remove it. For JSON logs, replace loguru's default sink with a serialized one,
  as below. Added next to the default sink, it prints every record a second time.

```diff
  import sys

  from loguru import logger

- permit = Permit(token="<YOUR_API_KEY>", log={"enable": True, "json": True})
+ permit = Permit(token="<YOUR_API_KEY>", log={"enable": True})
+ logger.remove()
+ logger.add(sys.stderr, serialize=True)
```

### R6. The old model names are removed

- **What changed:** the model names the API schema replaced are gone from `permit` and
  `permit.api.models`. permit 3.x kept them without a warning: the ten OPAL data names referred
  to the new classes, and `PaginatedResultAccessRequestRead` was a class no SDK method
  returned.

    | Removed | Use instead |
    | --- | --- |
    | `DataGeneratorLibSchemasSchemaOpalDataConditionSetData`, `PermitBackendSchemasSchemaOpalDataConditionSetData` | `ConditionSetData` |
    | `DataGeneratorLibSchemasSchemaOpalDataResourceInstanceAttributeData`, `PermitBackendSchemasSchemaOpalDataResourceInstanceAttributeData` | `ResourceInstanceAttributeData` |
    | `DataGeneratorLibSchemasSchemaOpalDataRoleData`, `PermitBackendSchemasSchemaOpalDataRoleData` | `RoleData` |
    | `DataGeneratorLibSchemasSchemaOpalDataTenantData`, `PermitBackendSchemasSchemaOpalDataTenantData` | `TenantData` |
    | `DataGeneratorLibSchemasSchemaOpalDataUserData`, `PermitBackendSchemasSchemaOpalDataUserData` | `UserData` |
    | `PaginatedResultAccessRequestRead` | `PaginatedResultAccessRequestList`, whose items are `AccessRequestList`, not `AccessRequestRead` |

- **Who is affected:** code that imports them.
- **What to do:** import the new names. An `isinstance` check against a new name matches what
  the old name matched.

```diff
- from permit import PermitBackendSchemasSchemaOpalDataRoleData
+ from permit import RoleData
```

### R7. Other names no longer importable

- **What changed:** these names are gone too. permit 3.x did not warn about them.

    | Name | Use instead |
    | --- | --- |
    | `permit.utils.pydantic_version`, and its `PYDANTIC_VERSION` | `pydantic.VERSION`, a string. `PYDANTIC_VERSION` was a tuple of ints, parsed from it. permit 4.0 always runs on pydantic 2, so a branch for pydantic 1 can go |
    | `permit.api.deprecated`, with `DeprecatedApi` and the names it imported, such as `UsersApi` | each name from its own module, such as `UsersApi` from `permit.api.users`. `DeprecatedApi` has no replacement |
    | `SyncDeprecatedApi` from `permit.api.sync_api_client` | none |
    | `BaseModel`, `Extra` from `permit` or `permit.api.models` | `pydantic.v1`, which 3.x's were on pydantic 2, to keep your models as they are (on Python 3.14, with pydantic 2.13 or later); or `pydantic`, to make them pydantic 2 models |
    | `permit.utils.deprecation`, and its `deprecated` decorator | `typing_extensions.deprecated`, or `warnings.deprecated` on Python 3.13 and later, which type checkers also read |
    | `TData` from `permit.api.base` | your own `TypeVar`, such as `TypeVar("TData", bound=pydantic.BaseModel)` |
    | `PERMIT_MODULE` from `permit.logger` | the string `"permit"`, the value it held |

    `AnyUrl`, `EmailStr`, `Field`, `conint` and `constr` can still be imported from `permit` and
    `permit.api.models`, but they are now pydantic 2's, not `pydantic.v1`'s. Import them from
    pydantic itself.

- **Who is affected:** code that imports them.
- **What to do:** as the table says.

```diff
- from permit.utils.pydantic_version import PYDANTIC_VERSION
+ import pydantic

- pydantic_major = PYDANTIC_VERSION[0]
+ pydantic_major = int(pydantic.VERSION.split(".")[0])
```

## pydantic 2 models

In permit 3.x the SDK's models were pydantic v1 models: with pydantic 2 installed, they came
from `pydantic.v1`. In 4.0 they are pydantic 2 models, and the API methods check their
arguments with pydantic 2's `validate_call`. 3.x could not warn about these changes. The
requests the SDK sends are the same; what changes is how your code works with the models, and
what invalid input raises.

### M1. The v1 model methods are deprecated

- **What changed:** the SDK's models are pydantic 2 models. pydantic v1's method names still
  work on them, but pydantic warns at each call with `PydanticDeprecatedSince20`, a
  `DeprecationWarning`, and type checkers report them as deprecated. pydantic 3 removes them.
  The fields in `Model.__fields__` are pydantic 2's `FieldInfo`, though, which has no
  `required`, `outer_type_` or `type_`: reading one raises `AttributeError`. The pydantic 2
  names, which 3.x refused (T2), now work and type-check.
- **Who is affected:** code that calls the v1 methods on SDK models or model classes. A test run
  that turns warnings into errors fails at each call.
- **What to do:** use the pydantic 2 names:

    | pydantic v1 | pydantic 2 |
    | --- | --- |
    | `.dict()` | `.model_dump()` |
    | `.json()` | `.model_dump_json()` |
    | `Model.parse_obj(data)` | `Model.model_validate(data)` |
    | `Model.parse_raw(text)` | `Model.model_validate_json(text)` |
    | `.copy(update=...)` | `.model_copy(update=...)` |
    | `Model.construct(...)` | `Model.model_construct(...)` |
    | `Model.schema()` | `Model.model_json_schema()` |
    | `Model.__fields__` | `Model.model_fields` |
    | `field.required` | `field.is_required()` |
    | `field.outer_type_`, `field.type_` | `field.annotation` |
    | `.__fields_set__` | `.model_fields_set` |
    | `pydantic.v1.parse_obj_as(T, data)` | `pydantic.TypeAdapter(T).validate_python(data)` |

    The JSON text differs from 3.x's under either name: it has no spaces, and a UTC time ends
    with `Z`, not `+00:00`, as in `{"key":"alice","created_at":"2024-01-01T00:00:00Z"}`. The
    `pydantic.mypy` plugin checks the SDK's models; the `pydantic.v1.mypy` plugin that T3
    suggested for them is not needed.

```diff
  user = await permit.api.users.get("user-1")
- data = user.dict()
+ data = user.model_dump()
```

### M2. Subclasses are pydantic 2 models

- **What changed:** a subclass of an SDK model is a pydantic 2 model.
    - A validator imported from `pydantic.v1`, `@validator` or `@root_validator`, a `Config`
      class derived from `pydantic.v1.BaseConfig`, and a `pydantic.v1.Field(...)` as a
      field's default or in its annotation, such as `Annotated[str, Field(alias="nickname")]`,
      are refused: defining the class raises `TypeError`, which lists each of them. pydantic 2
      would skip such a validator without a word, take every pydantic 1 default from such a
      `Config` over the SDK model's settings, such as `extra='ignore'`, which drops the fields
      the API adds, take such a `Field` default as the value itself, and ignore such a `Field`
      in an annotation, each without its constraints or alias. The SDK stops the class rather
      than let it build models that don't validate as its code says. It does not find a
      `Field` in an annotation that pydantic can resolve only later, when the model is
      rebuilt, such as one that names a class defined further down.
    - `@validator` and `@root_validator` imported from `pydantic` still run, but pydantic warns
      with `PydanticDeprecatedSince20` when the class is defined. A `@root_validator` without
      `pre=True` or `skip_on_failure=True` is refused: pydantic raises `PydanticUserError`. A
      plain `class Config:` warns too, and pydantic ignores its keys that pydantic 2 renamed,
      such as `orm_mode`, with a `UserWarning`.
    - The SDK applies a subclass's serializers to the requests it sends, but not one with
      `when_used="json"`: it dumps the model in pydantic's Python mode.
- **Who is affected:** code that subclasses SDK models.
- **What to do:** use `@field_validator` for `@validator`, `@model_validator` for `@root_validator`,
  `pydantic.Field` for `pydantic.v1.Field`, and `model_config = ConfigDict(...)` for
  `class Config:`, with the settings' pydantic 2 names (`orm_mode` is `from_attributes`). A
  validator's signature changes too: a field validator takes `(cls, value)` or
  `(cls, value, info)`, not `values`; a root validator becomes `@model_validator(mode="before")`,
  which gets the input, or `mode="after"`, which gets the model. A subclass keeps the SDK model's
  settings, such as keeping the fields the API adds, unless its `model_config` sets them.

```diff
- from pydantic.v1 import validator
+ from pydantic import ConfigDict, field_validator

  class Document(ResourceRead):
-     class Config:
-         frozen = True
+     model_config = ConfigDict(frozen=True)

-     @validator("key")
+     @field_validator("key")
+     @classmethod
      def no_admin(cls, value):
          if value == "admin":
              raise ValueError("admin is reserved")
          return value
```

### M3. Invalid input raises pydantic.ValidationError

- **What changed:** invalid input to an SDK model or API method raises
  `pydantic.ValidationError`. With pydantic 2 installed, permit 3.x raised
  `pydantic.v1.ValidationError`, a different class, so `except pydantic.v1.ValidationError` no
  longer catches it.
- **Who is affected:** code that catches `pydantic.v1.ValidationError` around SDK calls. Code
  that catches both classes, as 3.x's D3 suggested, keeps working.
- **What to do:** catch `pydantic.ValidationError`. Keep `pydantic.v1.ValidationError` only
  where the same code also validates your own pydantic v1 models. `permit.ValidationError` is
  not the exception: it is an API model with the same name.

```diff
- from pydantic.v1 import ValidationError
+ from pydantic import ValidationError

  try:
      await permit.api.users.create({"key": "user-1", "email": "not an email"})
  except ValidationError as error:
      problems = error.errors(include_input=False)
```

### M4. What a ValidationError holds

- **What changed:** the error is pydantic 2's:
    - The message has one entry per error, with its type and, for most types, a link, and
      doesn't repeat the refused value, as in 3.x:

        ```text
        1 validation error for UserCreate
        key
          Input should be a valid string [type=string_type]
            For further information visit https://errors.pydantic.dev/2.13/v/string_type
        ```

      The reason for a refused email address is "value is not a valid email address", as in
      3.x, without email-validator's detail, which can quote part of the address.
    - The entries of `errors()` have pydantic 2's keys: `type`, `loc`, `msg` and `input`,
      `url` for most types, and `ctx` for some, such as `max_length` for `string_too_long`.
      Their values are pydantic 2's: `string_type` and "Input should be a valid string" where
      pydantic 1 had `type_error.str` and "str type expected".
    - **`errors()` and `json()` don't include the input** either: the `input` of every entry
      is `"<hidden>"`, and the error isn't chained to one that holds it. That goes for a
      missing field or argument too, where pydantic's `input` is everything that was given
      beside it. It holds for an error the SDK raises: from building a model, from a model's
      `model_validate` methods, from the arguments of an API method, and from an answer the
      SDK parses. An error from a validator of yours that an SDK model is part of has
      pydantic's `input`, and pydantic's reason for an email address: a
      `pydantic.TypeAdapter`, a model of yours with an SDK model as a field, or a framework
      that validates a request as an SDK model.
    - What still shows part of the input: `loc` names the keys of a dict that was given, as
      in 3.x; a parser's message can quote one character of the value and its position, or
      give its length, such as the first character a UUID doesn't allow or the length of a
      UUID that is too short or too long; and a traceback that records each frame's variables
      shows the arguments of the call.
    - For an API method, `loc` gives a positional argument as its index, `1` for the first
      argument after `self`, and a keyword argument as its name. The error's `title`, which
      starts its message, is the class and method, such as `UsersApi.get`; 3.x gave the
      method's name, such as `Get`.
- **Who is affected:** code that parses the message, reads `errors()`, or logs or returns
  `errors()` or `json()`.
- **What to do:** match on `type` and `loc`, not on the message. Before you log or return the
  errors of a validator of yours, leave the input out: `error.errors(include_input=False)` or
  `error.json(include_input=False)`.

### M5. Async methods check their arguments when awaited

- **What changed:** an async API method checks its arguments when its coroutine runs, not when
  it is called. In 3.x, `coro = permit.api.users.get(object())` raised `ValidationError` at once;
  in 4.0 that line returns a coroutine, and `await coro` raises. The blocking client still raises
  at the call. The async API methods are coroutine functions now, so `unittest.mock.patch()` and
  `create_autospec()` replace one with an `AsyncMock`, where 3.x gave a `MagicMock`.
- **Who is affected:** code that creates a coroutine and awaits it later, as with
  `asyncio.gather()` or `asyncio.create_task()`, and relies on an invalid argument raising at
  the call. Also tests that patch an async API method and set its `return_value` to an
  awaitable, such as a `Future`, or its `side_effect` to a plain function that returns a
  coroutine: `await` now returns that awaitable.
- **What to do:** handle `ValidationError` where the coroutine is awaited. In such a test, set
  `return_value` to the value itself, or `side_effect` to an `async def` function, which works
  with 3.x too.

### M6. Stricter validation

- **What changed:** pydantic 2 refuses some input that pydantic 1 converted. Each of these worked
  in 3.x and raises `ValidationError` in 4.0:
    - a bool for a string field: `UserCreate(key=True)` gave the key `"True"`;
    - a float with a fraction for an int field: `permit.api.users.list(per_page=10.5)` asked for
      10 users;
    - a model of another class where an SDK model is expected:
      `permit.api.users.create(user)` with a `UserRead` turned it into a `UserCreate`, and sent
      its read-only fields too;
    - a list of pairs for a dict field, such as `attributes=[("team", {...})]`;
    - a key that ends in a newline: `UserCreate(key="alice\n")` was accepted, and the newline
      was sent.

    `users.sync()` with a dict raises it too when the dict's only invalid values are of these
    kinds: a bool for a string field, or a list of pairs or a model of another class for
    `attributes` or a role assignment. 3.x sent such a dict, converted where pydantic 1 could
    convert it, such as `True` as `"True"`. A dict with another invalid value is handled as in
    3.x, and sent as it is if its `key` is valid.

    Numbers for string fields are still accepted, as in 3.x: `UserCreate(key=123).key` is
    `"123"`, and `permit.api.users.get(123)` requests `/users/123`. pydantic 2 also accepts two
    inputs that 3.x refused: an `Enum` member for a string field, taken as its value, and a
    date without a time, such as `2024-01-02`, for a `datetime` field, taken as midnight with no
    time zone.
- **Who is affected:** code that passes such values.
- **What to do:** pass what the field declares: `str()` for a string field, `round()` or
  `int()` for an int field, whichever you meant, a dict for a dict field, and the key without
  the newline. Where a method takes a model, pass that model or a dict of its fields.

```diff
- await permit.api.users.create(existing_user)
+ await permit.api.users.create(
+     existing_user.model_dump(include={"key", "email", "first_name", "last_name", "attributes"})
+ )
```

### M7. URL fields hold AnyUrl, not str

- **What changed:** the URL fields of the SDK's models hold pydantic 2's `AnyUrl`, which is not
  a `str`; pydantic v1's was. It writes a URL with no path with a `/` path: the API's
  `https://docs.permit.io` reads as `https://docs.permit.io/`. The fields are `support_link` of
  `ErrorDetails`, `redirect_to` of `EmailTemplateRead` and `EmailTemplateUpdate`, `domain` of
  `MailgunEmailConfigurationCreate` and `MailgunEmailConfigurationRead`, and `backend_tier` of
  `PDPContext`. The message of a `PermitApiDetailedError` ends with the support link, with the
  `/`; its `support_link` property is still a `str`.
- **Who is affected:** code that uses one of these fields as a string, such as with `==`,
  `.startswith()` or `json.dumps()`, or that matches the link in an error message.
- **What to do:** `str(field)`, and expect the `/`.

```diff
- assert details.support_link == "https://docs.permit.io"
+ assert str(details.support_link) == "https://docs.permit.io/"
```

### M8. Email configurations are root models

- **What changed:** `EmailConfigurationCreate` and `EmailConfigurationRead` are pydantic 2
  `RootModel`s. The configuration they hold is `.root`, not `.__root__`, and you build one from
  the configuration itself, not with `__root__=`. They don't keep fields the API adds; the
  configurations in them do.
- **Who is affected:** code that reads or sets `__root__` on them.
- **What to do:** use `.root`.

```diff
- provider = configuration.__root__.email_provider_type
+ provider = configuration.root.email_provider_type
```

## Other changes in 4.0

These need no code change unless your code relies on the old behaviour:

- permit 4.0.0 sends the same requests as 3.2.0, call by call: the same method, path, query and
  body. Fields set to `None` are sent as `null`, unset fields are left out, fields the SDK's
  models don't define are sent, and numbers in string fields are sent as strings.
- A field that takes a string, a number or a bool keeps the type of the value it is given: in
  a 422 error's details, a `loc` item that is a number stays an `int` (3.x gave `"0"`), and a
  value in the `settings` of `ElementsConfigCreate`, `ElementsConfigUpdate` and
  `ElementsConfigRead` stays `True`, `False` or `"123"` (3.x gave `1`, `0` and `123`).
- An aware `datetime` field's `tzinfo` is pydantic's `TzInfo`, not `datetime.timezone`. `==`
  and arithmetic work as before, but `value.tzinfo is timezone.utc` is `False`.
- `MonthlyUsage.monthly_tenants` accepts repeated items: pydantic 2 has no `unique_items`.
- A model you pass to a method is passed on as it is; pydantic 1 copied it. The SDK does not
  change its arguments.
- A model with a field you set, after it was validated, to a value of another type is dumped
  and sent as it is, as in 3.x. The SDK's models turn off pydantic 2's warning for that, which
  repeats the value: `model_dump(warnings=True)` asks for it.
- `==` between an SDK model and a dict, or a model of another class, is `False`. pydantic 1
  compared the `.dict()` of each side: a `RoleAssignmentCreate` and a `RoleAssignmentRemove`
  with the same fields were equal, and so were a model and a dict of all its fields. pydantic
  2 compares models of the same class only. To compare values, compare `model_dump()` output:

    ```diff
      expected = RoleAssignmentCreate(role="editor", tenant="default", user="alice")
      removal = RoleAssignmentRemove(role="editor", tenant="default", user="alice")
    - assert removal == expected
    + assert removal.model_dump() == expected.model_dump()
    ```

- An SDK model is a `pydantic.BaseModel`, not a `pydantic.v1.BaseModel`: a check such as
  `isinstance(value, pydantic.v1.BaseModel)` is `False` for it. A JSON encoder written for 3.x
  that serializes v1 models then raises "Object of type RoleAssignmentCreate is not JSON
  serializable":

    ```diff
      def default(value):
    -     if isinstance(value, pydantic.v1.BaseModel):
    -         return value.dict()
    +     if isinstance(value, pydantic.BaseModel):
    +         return value.model_dump(mode="json")
          raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")
    ```

- `PermitConnectionError` derives from `PermitError` directly (R2). Timeouts still raise an
  error that is both a `PermitConnectionError` and an `asyncio.TimeoutError`.
- If a call's coroutine on the blocking client, `permit.sync`, raises `SystemExit` or
  `KeyboardInterrupt` on the client's event loop, the calling thread gets it, and the client's
  next call works. In 3.x the call kept waiting, and the next call raised
  `RuntimeError: Event loop is closed`. Ctrl+C during a blocking call cancels the call's
  coroutine on the event loop, and Ctrl+C during `close()` leaves the client usable.

## Staying on 3.x for now

If you can't move to 4.0.0 yet, stay on the last 3.x minor version, 3.2.x:
`permit>=3.2.0,<4`. It gets security fixes, and only those, for 12 months after 4.0.0's release
date, the date the
[security policy](https://github.com/permitio/permit-python/blob/main/SECURITY.md#supported-versions)
gives. A security fix can raise a dependency floor past an advisory rated HIGH or above. Its
deprecation warnings keep naming what 4.0 removes, so you can clear R1 to R5 before you move.
3.2.x needs Python 3.11 or later. If you can't leave Python 3.10 yet, you can't install it:
stay on 3.0.1, `permit>=3.0.1,<3.1`, which gets no fixes, until you move to Python 3.11.

## Migrate to 4.0 with an AI agent

The
[`permit-python-4-migration`](https://github.com/permitio/permit-python/tree/main/skills/permit-python-4-migration)
skill walks an AI agent, such as Claude Code, through this guide: it checks your Python and
pydantic versions and stops before editing anything if the project still allows or runs on
Python 3.10 or pydantic 1, scans the project, updates the dependencies, applies the mechanical
edits, brings every judgement call to you, and runs your tests, type checker and linter. A
project still on permit 2.x runs the `permit-python-3-migration` skill first (see
[Migrate with an AI agent](#migrate-with-an-ai-agent)).

To install it:

- copy the `skills/permit-python-4-migration` folder from this repository into your project's
  `.claude/skills/` directory (or `~/.claude/skills/` for every project); or
- download `permit-python-4-migration.skill` from the
  [4.0.0 release](https://github.com/permitio/permit-python/releases) and unzip it there. The
  file is a zip archive of the same folder.

Then ask the agent to upgrade permit to 4.0.0, or run `/permit-python-4-migration` in Claude Code.
The skill's scanner is read-only and runs on its own:

```bash
python3 .claude/skills/permit-python-4-migration/scripts/scan.py . --json
```

# Upgrading from permit 2.x to 3.0.0

permit 3.0.0 is a major release. It raises the minimum Python to 3.10, raises the dependency
floors to versions without known vulnerabilities, ships type information, and fixes several
methods that could never have worked. Most projects need only the dependency changes. This guide
lists every breaking change, who it affects, and what to do.

Each change has an ID (C1, A2, ...). The same IDs are used by the
[migration skill](https://github.com/permitio/permit-python/tree/main/skills/permit-python-3-migration),
which can do the upgrade for you with an AI agent: see
[Migrate with an AI agent](#migrate-with-an-ai-agent). To go on to 4.0.0, follow
[Upgrading from permit 3.x to 4.0.0](#upgrading-from-permit-3x-to-400) above.

## Contents

- [Who must act](#who-must-act)
- [Before you upgrade](#before-you-upgrade)
- [Compatibility](#compatibility): C1-C3
- [API](#api): A1-A7
- [Wire behaviour](#wire-behaviour): W1-W6
- [Typing](#typing): T1-T3
- [Deprecations (removed in 4.0)](#deprecations-removed-in-40): D1-D3
- [Other fixes you may notice](#other-fixes-you-may-notice)
- [Staying on 2.x for now](#staying-on-2x-for-now)
- [Migrate with an AI agent](#migrate-with-an-ai-agent)

## Who must act

Everyone who upgrades needs:

- **Python 3.10 or later** (C1). On Python 3.8 or 3.9, `pip install -U permit` keeps 2.x without
  an error. See [Staying on 2.x for now](#staying-on-2x-for-now). permit 3.1.0 and later need
  Python 3.11; on 3.10, pip installs 3.0.1.
- **The new dependency floors** (C3):

    | Package | permit 2.8.3 | permit 3.0.0 |
    | --- | --- | --- |
    | `aiohttp` | `>=3.12.14,<4` | `>=3.14.3,<4` |
    | `pydantic` | `>=1.10.7` | `>=1.10.18,<2` or `>=2.4.2` on Python 3.10-3.12; `>=1.10.18,<2` or `>=2.8.0` on 3.13; `>=1.10.25,<2` or `>=2.13` on 3.14 |
    | `typing-extensions` | `>=4.5.0,<5` | `>=4.14.0,<5` |
    | `loguru` | `>=0.7.0,<1` | `>=0.7.3,<1` |
    | `httpx` | `>=0.24.1,<1` | not required (C2) |
    | `zipp` | `>=3.19.1` | not required |

    permit 3.1.0 raises three of these floors again, to `aiohttp>=3.14.5,<4`,
    `typing-extensions>=4.16.0,<5` and `loguru>=0.8.0,<1`, and raises multidict, which permit
    3.0.x allowed from 4.5, to `multidict>=6.9.1,<7`. It also adds `yarl>=1.25.1,<2`, which that
    aiohttp floor already requires. permit 3.2.0 raises multidict again, to
    `multidict>=7.2.1,<8`, and adds `dnspython>=2.9.2,<3` and `idna>=3.19,<4` (C3).

Code changes are needed only if you:

- import `httpx`, `certifi`, `anyio` or another package C2 lists without declaring it (C2);
- type-check your code (T1-T3);
- call `resource_relations.list()` (A1), or `authorized_users()`, `get_user_permissions()` or
  `filter_objects()` on the blocking `permit.sync.Permit` (A2);
- import a removed name (A3, A6);
- percent-encode a key or id yourself before passing it, as with `urllib.parse.quote()`, and
  move to permit 3.1.0 (A7);
- read audit logs, relationship tuples or API keys (A4, A5);
- pass `None` for a field in a create, sync or update call, as a model field or a dict value (W1);
- assert on the exact requests permit sends, in HTTP mocks or recorded fixtures (W2-W6);
- parse loguru's default log line, or need it unchanged: permit 3.1.0 moves loguru to 0.8.0,
  which adds the UTC offset to it (C3).

The deprecations (D1, D2) keep working in 3.x and warn. permit 4.0.0 removes them.

## Before you upgrade

- [ ] Every place the project runs uses Python 3.10 or later: `requires-python`, Docker images,
      CI matrices, `.python-version` (C1).
- [ ] If your code imports `httpx`, `certifi`, `anyio` or another package C2 lists, it declares
      it itself (C2).
- [ ] No pin holds `aiohttp`, `pydantic`, `typing-extensions`, `loguru`, `multidict`, `yarl`,
      `dnspython` or `idna` below the new floors (C3).
- [ ] You know whether you're on pydantic 1 or 2 (D1).
- [ ] Optional: list what the upgrade touches with the scanner. It is read-only, needs only the
      standard library and runs on Python 3.8+, so it works before you move. It ships with the
      migration skill, not with the permit package: install the skill first (see
      [Migrate with an AI agent](#migrate-with-an-ai-agent)), then run
      `python3 .claude/skills/permit-python-3-migration/scripts/scan.py .` from your project's
      root.
- [ ] Change the requirement (P1), reinstall, and run your tests and type checker.

### P1. The permit requirement

```diff
- permit>=2.8,<3
+ permit>=3.0.0,<4
```

Then regenerate your lock file (`uv lock`, `poetry lock`, `pipenv lock`, `pip-compile`). A
requirements file compiled by `pip-compile` or `uv pip compile` is a lock too: regenerate it
rather than editing it. A regenerated lock no longer lists `httpx` and the packages that came with
it, so declare the ones your code imports first (C2).

## Compatibility

### C1. Python 3.10 or later

- **What changed:** permit 3.0.0 requires Python 3.10 (`python_requires>=3.10`). This can't be
  avoided: aiohttp 3.14.3, the first release that fixes CVE-2026-69244, requires 3.10.
  Python 3.8 was already unsupported in practice, since the old aiohttp floor needed 3.9.
  permit 3.1.0 requires Python 3.11: Python 3.10 reached its end of life in October 2026, and
  the fixes for two dnspython advisories (CVE-2026-114605 and CVE-2026-128089) need 3.11.
  email-validator, which pydantic uses for email fields, installs dnspython. On 3.10, pip
  quietly keeps 3.0.1.
- **Who is affected:** projects on Python 3.8 or 3.9. pip on those versions quietly keeps the
  old, vulnerable permit.
- **What to do:** move to Python 3.10 or later, or see
  [Staying on 2.x for now](#staying-on-2x-for-now).

```diff
  [project]
- requires-python = ">=3.8"
+ requires-python = ">=3.10"
```

### C2. httpx is no longer installed with permit

- **What changed:** permit no longer depends on `httpx` or `zipp`, so neither is installed with
  it, and nor are the packages that came only through httpx: `httpcore`, `h11`, `anyio`,
  `certifi`, `sniffio` (with httpx releases before 0.28 and older anyio releases) and
  `exceptiongroup` (on Python 3.10). The SDK never imported any of them.
- **Who is affected:** code that imports one of them but relied on permit to install it, such as
  `import httpx`, or `ssl.create_default_context(cafile=certifi.where())`.
- **What to do:** declare it yourself. `httpx>=0.24.1,<1` is the range permit 2.x required. For
  the others, check first whether another dependency still installs them (FastAPI and Starlette
  depend on anyio, requests on certifi).

```diff
  permit>=3.0.0,<4
+ httpx>=0.24.1,<1
```

### C3. Higher dependency floors

- **What changed:** the floors in the table under [Who must act](#who-must-act). The old floors
  either no longer install or import cleanly on the Pythons the SDK supports, or carry known
  advisories:
    - pydantic 2.0 to 2.4.1 are excluded on every Python. Under pydantic 2 the SDK validates emails
      with the `pydantic.v1` copy bundled in pydantic, and only 2.4.2 and later bundle one fixed
      for CVE-2024-3772. pydantic 1.10.18 is the first 1.10 release without about 2,400
      import-time warnings on Python 3.13.
    - On Python 3.13, pydantic 2.4.2 to 2.7.x have no `pydantic-core` wheels; on 3.14, earlier
      releases crash on `import permit`.
    - typing-extensions releases before 4.6 break `import permit` on Python 3.12 and later, releases
      before 4.12 break it on 3.13 and later, and 4.12-4.13 lose `TypedDict` keys on 3.14.
    - loguru releases before 0.7.3 warn on 3.14 about an asyncio API that Python 3.16 removes.
    - permit 3.1.0 raises the aiohttp floor again, to `aiohttp>=3.14.5,<4`: aiohttp 3.14.3 has
      advisories that 3.14.4 fixes. A project whose aiohttp pin allows nothing from 3.14.5 up
      does not get permit 3.1.0.
    - permit 3.1.0 also raises the loguru floor, to `loguru>=0.8.0,<1`, the release it is tested
      on, which fixes CVE-2026-120217, a ReDoS in loguru 0.7.3's colour-markup parser. A
      project whose loguru pin allows nothing from 0.8.0 up does not get permit 3.1.0, and
      every other project runs loguru 0.8.0 or later with it. loguru 0.8.0 adds the UTC offset
      to the time in its default format:
      `2026-12-09 10:15:00.123 +02:00 | INFO     | app:main:12 - message`. Every sink added
      without `format=` uses that format, file sinks included, and so does the `text` of a
      serialized record. The SDK adds no sink of its own, so its lines change with yours.
      On stdout and stderr sinks added without `colorize=`, the default sink among them,
      loguru 0.8.0 leaves out colour when `NO_COLOR` is non-empty, and colours a stream that is
      not a terminal when `FORCE_COLOR` is non-empty. It also leaves out colour when `TERM` is
      `dumb`, unless `FORCE_COLOR` is non-empty or loguru detects PyCharm or a CI system it
      knows. `colorize=` and `LOGURU_COLORIZE` override all three. A `logging.Handler` used as
      a sink now drops records below the handler's level, and serialized records gain a
      `record.template` field. loguru's changelog lists the rest.
    - permit 3.1.0 also raises the typing-extensions floor, to `typing-extensions>=4.16.0,<5`, the
      release it is tested on. A project whose typing-extensions pin allows nothing from 4.16.0 up
      does not get permit 3.1.0.
    - permit 3.1.0 also raises the multidict floor, to `multidict>=6.9.1,<7`, from the 4.5 that
      permit 3.0.x allowed: multidict 6.7.0 to 6.9.0 are affected by CVE-2026-104874, a
      reference leak in the items-view union and subtraction. A project whose multidict pin
      allows nothing from 6.9.1 up does not get permit 3.1.0. permit 3.2.0 requires
      `multidict>=7.2.1,<8`, the release it is tested on, so a project whose multidict pin
      allows nothing from 7.2.1 up, a `<7` cap included, does not get permit 3.2.0. multidict
      7 is a new major: it makes `istr` final, and `keys()` and iteration over a multidict
      yield each key once, while `items()` and `len()` still count every pair. A project that
      imports multidict itself checks those uses when it raises the pin.
    - permit 3.1.0 also declares yarl, which it imports directly, as `yarl>=1.25.1,<2`. aiohttp
      3.14.4 and later already require yarl 1.25.1, so this adds no limit beyond the aiohttp
      floor. A project whose yarl pin allows nothing from 1.25.1 up does not get permit 3.1.0.
    - permit 3.2.0 also declares dnspython, as `dnspython>=2.9.2,<3`. permit does not import
      it: email-validator, which pydantic uses for email fields, installs it and allows
      releases back to 1.15.0. Releases before 2.9.2 have CVE-2026-128089, and releases before
      2.9.0 also CVE-2026-114605, both HIGH. Without the floor, a project that already had one
      of them kept it when it installed permit. A project whose dnspython pin allows nothing
      from 2.9.2 up does not get permit 3.2.0.
    - permit 3.2.0 also declares idna, as `idna>=3.19,<4`, the release it is tested on. permit
      does not import it: yarl and email-validator install it and allow releases back to 2.0.
      Releases before 3.7 have CVE-2024-3651, and releases before 3.15 CVE-2026-45409, both
      MEDIUM. A project whose idna pin allows nothing from 3.19 up does not get permit 3.2.0.
- **Who is affected:** projects that pin one of these packages below its floor. loguru 0.8.0's
  new default format also reaches every project that had an older loguru, pinned or not.
- **What to do:** raise the pin. To keep loguru 0.7's log line, pass loguru 0.7's default
  format, shown below, as `format=` to each sink you add, starting with one in place of the
  default sink: `logger.remove()`, then `logger.add(sys.stderr, format=...)`. Or set the
  `LOGURU_FORMAT` environment variable to that format before the process starts, which
  changes the default for every sink. It is 0.8.0's default format with
  `{time:YYYY-MM-DD HH:mm:ss.SSS}` in place of `{time:YYYY-MM-DD HH:mm:ss.SSS Z}`.

```diff
- aiohttp==3.12.14
+ aiohttp>=3.14.5,<4
```

```python
import sys

from loguru import logger

LOGURU_0_7_FORMAT = (
    "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
    "<level>{level: <8}</level> | "
    "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>"
)
logger.remove()
logger.add(sys.stderr, format=LOGURU_0_7_FORMAT)
```

Breaking change 4 in the release notes, the typed package, is covered under [Typing](#typing).

## API

### A1. resource_relations.list() returns a page

- **What changed:** `permit.api.resource_relations.list()` returns `PaginatedResultRelationRead`.
  The relations are in `.data`, the total in `.total_count`.
- **This is a bug fix. The method could not work before it.** The API always returned a
  paginated `{"data": [...], ...}` envelope, and 2.x declared `List[RelationRead]`, so every call
  raised `ValidationError: value is not a valid list`. No working code depends on the old type.
- **Who is affected:** code that calls `resource_relations.list()`, and tests that mock its
  response as a plain list.
- **What to do:** read `.data`. Make mocks of `GET .../resources/{key}/relations` return the page,
  `{"data": [...], "total_count": n, "page_count": 1}`.

```diff
- relations = await permit.api.resource_relations.list("document")
+ relations = (await permit.api.resource_relations.list("document")).data
```

### A2. Three permit.sync.Permit methods are synchronous

- **What changed:** on the blocking client, `permit.sync.Permit`, the methods
  `authorized_users()`, `get_user_permissions()` and `filter_objects()` return their result
  directly, like `check()` and `bulk_check()`. The async `permit.Permit` is unchanged and still
  needs `await`.
- **This is a bug fix. These methods could not work before it.** In 2.x the blocking client
  inherited all three unchanged from the async class, so calling one without `await` returned a
  coroutine instead of a result, and awaiting it, or passing it to `asyncio.run()`, raised
  `RuntimeError: This event loop is already running`. No working code depends on the old
  behaviour.
- **Who is affected:** code that calls these three methods on `permit.sync.Permit`, and tests
  that replace them with `AsyncMock`.
- **What to do:**
    - In synchronous code, call the method directly, without `await` or `asyncio.run()`.
    - In `async` code, prefer the async `permit.Permit` and keep the `await`. Dropping the `await`
      works too, but the blocking call then blocks the event loop while it waits.
    - In tests, replace `AsyncMock` doubles of these methods on the blocking client with `Mock`
      (or `MagicMock`), keeping their `return_value`. An `AsyncMock` now hands your code a
      coroutine.

```diff
  from permit.sync import Permit

  permit = Permit(token="...")
- users = asyncio.run(permit.authorized_users("read", "document:1"))
+ users = permit.authorized_users("read", "document:1")
```

### A3. Removed symbols

- **What changed:** these names are removed:
    - `ContextStore.register_transform()`, `ContextStore.transform()` and `ContextTransform`.
      The SDK never called `transform()`, so a registered transform never affected a check.
      `transform()` applied the registered functions only when your own code called it.
    - `ApiKeyLevel`, a deprecated alias of `ApiKeyAccessLevel`.
    - `LoginAsErrorMessages`, `OpaResult` and the `JWT` alias. None of them had a caller.
- **Who is affected:** code that imports them.
- **What to do:**
    - `ApiKeyLevel`: use `ApiKeyAccessLevel` from `permit.api.context`. It has the same members.
    - `JWT`: use `str`.
    - `register_transform()`: delete the call; no check ever ran the transform, so deleting it
      changes no decision. If you want its effect, apply it to the context you pass to `check()`,
      and expect decisions to change.
    - `transform()`: call the functions you registered on the context yourself.
    - `LoginAsErrorMessages` and `OpaResult`: define what you need in your own code. The messages
      were `"User not found"`, `"Tenant not found"`, `"Invalid user permission level"` and
      `"Forbidden access"`; `OpaResult` was a model with one field, `allow: bool`.

```diff
- from permit.api.context import ApiKeyLevel
+ from permit.api.context import ApiKeyAccessLevel
```

### A4. Audit-log models accept what the API returns

- **What changed:** `pdp_config_id` on `AuditLogModel` and `DetailedAuditLogModel` is
  `Optional[UUID]`, and `DetailedAuditLogModel.objects` is optional. `objects` is `None` when the
  API sends `null`, and an empty dict, `{}`, when the log has no `objects` at all: that is the
  field's default, and it is not an `AuditLogObjectsModel`. `Engine.GENERIC` and
  `GenericEngineDecisionLog` are new.
- **This is a bug fix.** The API returns logs without a `pdp_config_id` or `objects`, and logs
  from the GENERIC engine; the old models rejected them with a `ValidationError`. No SDK method
  returns these models.
- **Who is affected:** code that parses audit logs with these models, and type-checked code that
  treats `pdp_config_id` as a plain `UUID`.
- **What to do:** check `pdp_config_id` for `None`. Check `objects` with
  `isinstance(log.objects, AuditLogObjectsModel)`, not `is not None`, which lets `{}` through.
  Handle `Engine.GENERIC` where you branch on the engine.

```diff
- config_id = log.pdp_config_id.hex
- user = log.objects.user_object
+ config_id = log.pdp_config_id.hex if log.pdp_config_id is not None else None
+ user = log.objects.user_object if isinstance(log.objects, AuditLogObjectsModel) else None
```

### A5. Relationship-tuple and API-key models accept what the API returns

- **What changed:** `object_id` on `RelationshipTupleRead` and `RelationshipTupleDetailedRead` is
  `Optional[UUID]`; `subject_details`, `relation_details`, `object_details` and `tenant_details`
  on `RelationshipTupleDetailedRead` are optional. `APIKeyOwnerType` gains `nats_pdp_config`.
- **This is a bug fix.** `relationship_tuples.list()` and `create()` raised `ValidationError` on a
  tuple whose `object_id` is null or absent, which the API documents as a tuple on every resource
  of the object's type. `environments.get_api_key()` raised on a key owned by
  `nats_pdp_config`.
- **Who is affected:** code that reads these attributes. Type checkers will ask for a `None`
  check.
- **What to do:** check for `None` before using them.

```diff
- ids = [t.object_id.hex for t in tuples]
+ ids = [t.object_id.hex for t in tuples if t.object_id is not None]
```

### A6. Other names no longer importable

- **What changed:** a few names that 2.x exposed only incidentally are gone. They are not in the
  release notes' list of removed symbols. The one most likely to be in use is
  `permit.PYDANTIC_VERSION`, which permit 2.x itself imported that way.
- **Who is affected:** code that imports one of them.
- **What to do:**

    | Name | Use instead |
    | --- | --- |
    | `PYDANTIC_VERSION` from `permit`, `permit.api.models` or `permit.pdp_api.base` | `permit.utils.pydantic_version.PYDANTIC_VERSION`, which permit 4.0.0 removes in turn (R7) |
    | `permit.enforcement.enforcer.set_if_not_none` | a copy of the helper in your code |
    | `T`, `TModel`, `TData`, `BaseModel`, `Extra`, `Field`, `Callable`, `TypeVar` from `permit.pdp_api.base` | your own `TypeVar`; `pydantic.v1`; `typing` |
    | `Callable`, `List` from `permit.utils.context`; `List` from `permit.api.resource_relations` | `typing` |
    | `Enum` from `permit.api.elements` | `enum` |
    | `RoleAssignmentsApi` from `permit.api.deprecated` | `permit.api.role_assignments` |
    | `iscoroutinefunction` from `permit.utils.sync` | `inspect` |

```diff
- from permit import PYDANTIC_VERSION
+ from permit.utils.pydantic_version import PYDANTIC_VERSION
```

### A7. permit 3.1.0 encodes the keys and ids in a URL path

- **What changed:** from permit 3.1.0, every method that puts a key or id in the URL path
  percent-encodes it, and raises `ValueError`, before anything is sent, for one that is empty,
  `.` or `..`, or has a `/`, `?`, `#`, `%`, `\` or control character. So do
  `ApiContext.set_project_level_context()` and `set_environment_level_context()` for the
  project and environment. No Permit key or id has any of these characters.
- **Who is affected:** code that percent-encodes a key before passing it, as in
  `users.get(quote("auth0|123", safe=""))`. 3.0.x sent the encoded key as it was and the API
  decoded it; 3.1.0 refuses it for its `%`. A key the encoding leaves as it is, such as
  `quote("alice")`, still works.
- **What to do:** pass the key itself. The SDK encodes it.

```diff
- user = await permit.api.users.get(quote(user_key, safe=""))
+ user = await permit.api.users.get(user_key)
```

## Wire behaviour

Same API, different bytes on the wire. Each change was checked against the API's request
definitions. Only W1 changes what the API does; the others matter only if you assert on the
requests permit sends.

### W1. An explicit None is sent as null

- **What changed:** a field you explicitly set to `None` is sent as `null`, so an update can clear
  a field. Fields you never set are still omitted.
- **Who is affected:** code that passes `None` for a field it doesn't mean to change, in a create,
  sync or update call. In 2.x, `exclude_none` dropped it: `users.update(key, UserUpdate(email=None))`
  sent `{}` and did nothing. In 3.0 it clears the email. A dict passed to a method that takes a
  model is validated into the model first, so `{"email": None}` behaves the same way. That
  includes `users.sync()`: `users.sync({"key": k, "first_name": u.first_name})` with
  `first_name` of `None` now sends `"first_name": null` where 2.x left the key out.
- **What to do:** pass a field only when it has a value, unless you mean to clear it.

```diff
- await permit.api.users.update(key, UserUpdate(first_name=first_name, last_name=last_name))
+ changes = {"first_name": first_name, "last_name": last_name}
+ await permit.api.users.update(key, UserUpdate(**{k: v for k, v in changes.items() if v is not None}))
```

### W2. users.assign_role() and unassign_role() omit unset fields

- **What changed:** `users.assign_role()` and `users.unassign_role()` leave out fields you didn't
  set, matching `role_assignments.assign()`.
- **Who is affected:** nobody, unless you assert on the request body. The API treats an omitted
  field and `null` the same for these fields.
- **What to do:** nothing.

### W3. elements.login_as() sends hyphenated UUIDs

- **What changed:** given `UUID` objects, `elements.login_as()` sends the canonical hyphenated form
  instead of 32-character hex.
- **Who is affected:** nobody, unless you assert on the request body. The API accepts both
  spellings and resolves them to the same record.
- **What to do:** nothing.

### W4. A 3xx response raises

- **What changed:** a 3xx response raises instead of being treated as success.
- **Who is affected:** nobody in practice. No 3xx is reachable on any path the SDK calls, and
  aiohttp follows redirects anyway.
- **What to do:** nothing.

### W5. Authorization: Bearer

- **What changed:** every `Authorization` header uses `Bearer`, not `bearer`.
- **Who is affected:** tests or proxies that match the header exactly. The scheme is
  case-insensitive (RFC 7235), so servers accept both.
- **What to do:** update exact matches.

```diff
- assert request.headers["Authorization"] == f"bearer {token}"
+ assert request.headers["Authorization"] == f"Bearer {token}"
```

### W6. The deprecated assign_role() and unassign_role() use the users route

- **What changed:** the deprecated `permit.api.assign_role()` and `unassign_role()` forward to
  `permit.api.users.assign_role()` and `unassign_role()`, so they send the request those methods
  send (`/users/{user}/roles`) instead of `/role_assignments`. Both have the same effect.
- **Who is affected:** HTTP mocks that expect `/role_assignments` from these calls.
- **What to do:** replace the calls (D2), which sends the same request, and update the mocks.

## Typing

### T1. permit ships type information

- **What changed:** `permit` is a typed package (PEP 561 `py.typed`). Type checkers used to skip
  it with `import-untyped`; now they check calls into it.
- **Who is affected:** projects that run mypy, pyright or another type checker. Genuine type
  errors in your code may now surface. Model constructors are typed by their fields, so a nested
  model field takes a model instance: `ResourceCreate(key="doc", name="Doc", actions={"read": {}})`
  runs, but a type checker rejects the nested dict.
- **What to do:** drop the settings that hid permit, and fix what the checker reports. For a
  nested field, build the nested model (`actions={"read": ActionBlockEditable()}`), or pass the
  whole payload to the API method as a dict, which methods that take a model accept.

```diff
- [[tool.mypy.overrides]]
- module = ["permit", "permit.*"]
- ignore_missing_imports = true
```

```diff
- from permit import Permit  # type: ignore[import-untyped]
+ from permit import Permit
```

### T2. pydantic 2 methods on SDK models

- **What changed:** the SDK's models are typed as the pydantic v1 models they have always been at
  runtime, on both pydantic majors. pydantic 2 methods such as `.model_dump()` on an SDK model now
  fail type checking.
- **Who is affected:** code that calls pydantic 2 methods on SDK models. Those calls already
  failed at runtime with `AttributeError`.
- **What to do:** use the pydantic v1 names: `.dict()`, `.json()`, `.parse_obj()`,
  `.parse_raw()`, `.copy()`, `.schema()`, `.__fields__`, `.__fields_set__`. In permit 4.0.0
  the models are pydantic 2 models, and the pydantic 2 names are the ones to use (M1).

```diff
  user = await permit.api.users.get("user-1")
- data = user.model_dump()
+ data = user.dict()
```

### T3. The mypy plugin

- **What changed:** nothing you must act on. No plugin is needed to type-check calls into permit.
- **Who is affected:** mypy users on pydantic 2 who want plugin checking of the SDK's models.
  `pydantic.mypy` does not recognise the SDK's v1 models.
- **What to do:** if you want it, add the `pydantic.v1.mypy` plugin. It can sit next to
  `pydantic.mypy`, which keeps checking your own pydantic 2 models. In permit 4.0.0,
  `pydantic.mypy` checks the SDK's models too, and they don't need `pydantic.v1.mypy` (M1):

```ini
[mypy]
plugins = pydantic.mypy, pydantic.v1.mypy
```

## Deprecations (removed in 4.0)

permit 4.0.0 removes D1 and D2, which work in 3.x and warn with a `DeprecationWarning` that
says what to use instead. D3 is a change 4.0 makes that 3.x cannot warn about.
[Upgrading from permit 3.x to 4.0.0](#upgrading-from-permit-3x-to-400) covers each of them.

### D1. pydantic 1 support is deprecated

- **What changed:** on pydantic 1, `import permit` warns once: "Support for pydantic 1 is
  deprecated and will be removed in permit 4.0. Upgrade to pydantic 2."
- **Who is affected:** projects on pydantic 1. A project that runs its tests with warnings as
  errors fails on `import permit` until it adds a filter.
- **What to do:** upgrade to pydantic 2. The SDK's models then come from `pydantic.v1`, so their
  methods stay the same, but invalid input raises `pydantic.v1.ValidationError` rather than
  `pydantic.ValidationError`. Catching `pydantic.v1.ValidationError` works under both majors in
  3.x, but not in 4.0 (see D3). Until you upgrade, the filter
  `ignore:Support for pydantic 1:DeprecationWarning` silences the warning. permit 4.0.0
  requires pydantic 2.10 or later (V2).

### D2. The flat permit.api methods are deprecated

- **What changed:** the 21 flat methods on `permit.api`, such as `permit.api.get_user()`, warn
  with their replacement: "permit.api.get_user() is deprecated and will be removed in permit 4.0;
  use permit.api.users.get() instead." The text differs from 2.x's ("use permit.api.users.get()
  instead"), so warning filters that match the old text need updating.
- **Who is affected:** code that calls them, on either client.
- **What to do:** call the replacement. Positional arguments keep their order, and each
  replacement returns what the deprecated method returned. permit 4.0.0 removes the flat
  methods: [R1](#r1-the-flat-permitapi-methods-are-removed) lists each one with its
  replacement and keyword changes. `permit` below stands for your client.

```diff
- user = await permit.api.get_user("user-1")
- await permit.api.assign_role("user-1", "editor", "default")
+ user = await permit.api.users.get("user-1")
+ await permit.api.users.assign_role({"user": "user-1", "role": "editor", "tenant": "default"})
```

### D3. In 4.0, the SDK's models become pydantic 2 models

- **What changes:** in 3.x the SDK's models are pydantic v1 models: with pydantic 2 installed,
  they come from `pydantic.v1`. permit 4.0.0 requires pydantic 2 and makes them pydantic 2
  models: see 4.0's M1 to M8 and [Other changes in 4.0](#other-changes-in-40). 3.x cannot warn
  about this, because the models it returns are still v1 models.
- **Who is affected:** code that catches `pydantic.v1.ValidationError` around SDK calls, calls
  the v1 model methods (`.dict()`, `.json()`, `.parse_obj()`, `.copy()`), checks
  `isinstance(obj, pydantic.v1.BaseModel)`, compares a model with `==` to a dict or a model of
  another class, or subclasses an SDK model.
- **What 4.0 changes for that code:**
  - Invalid input raises `pydantic.ValidationError`, which `except pydantic.v1.ValidationError`
    does not catch.
  - The v1 method names still work, but pydantic warns with `PydanticDeprecatedSince20`, a
    `DeprecationWarning`. The pydantic 2 names are `.model_dump()`, `.model_dump_json()`,
    `.model_validate()` and `.model_copy()`.
  - SDK models are not instances of `pydantic.v1.BaseModel`, and a model equals only a model
    of its own class with the same values, not a dict.
  - Subclasses need pydantic 2 syntax, such as `model_config` instead of `class Config`, and
    `@field_validator` instead of a validator imported from `pydantic.v1`, which 4.0 refuses.
- **What to do now:** with pydantic 2 installed, catch
  `(pydantic.ValidationError, pydantic.v1.ValidationError)`, which works in 3.x and in 4.0.
  Keep calling `.dict()` and `.json()` in 3.x: v1 models don't have the pydantic 2 names.

### Surfacing and silencing the warnings

Both clients issue the warning at the line that made the call. Python shows it by default only
when that line is in `__main__`, such as the script you run; pytest lists it in its warnings
summary.

- **To see them everywhere:** `python -W default::DeprecationWarning ...` or
  `PYTHONWARNINGS=default::DeprecationWarning`.
- **To fail on them**, which finds every deprecated call your tests reach, and raises before the
  request is sent:

    ```bash
    python -m pytest -W error::DeprecationWarning
    ```

    It also fails on each line that imports `PermitException`, or reads `permit.PermitException`
    or `permit.exceptions.PermitException`, as that line runs (an `except` clause reads it only
    when an exception reaches it). So does pickling or unpickling an instance of
    `PermitException` itself, not of `PermitConnectionError`; before Python 3.14, `pickle.dumps`
    reports it as a `PicklingError` ("attribute lookup PermitException on permit.exceptions
    failed"). A star import of `permit` or `permit.exceptions` binds `PermitException`, so it
    fails too, even where the code never uses the name: import the names the code uses
    instead. permit 4.0.0 removes `PermitException` (R2): catch `PermitConnectionError`
    instead. permit 2.7.0 to 3.0.0 warn on `import permit` itself
    ("Use PermitError instead"), from inside the SDK; on those, add
    `-W "ignore:Use PermitError instead:DeprecationWarning"`.
    It fails on each line that creates a client whose `log` settings set `json`, too: the SDK
    does not apply that setting, and permit 4.0.0 removes it, so remove it (for JSON logs, see
    [R5](#r5-the-json-log-setting-is-removed)). To fail on permit's flat methods only, use
    `-W "error:permit.api.:DeprecationWarning"`.

- **To silence them** while you migrate, add filters for the messages:

    ```ini
    # pytest.ini
    [pytest]
    filterwarnings =
        ignore:permit\.api\.\w+\(\) is deprecated:DeprecationWarning
        ignore:Support for pydantic 1:DeprecationWarning
        ignore:PermitException is deprecated:DeprecationWarning
        ignore:log\.log_as_json:DeprecationWarning
    ```

    In code: `warnings.filterwarnings("ignore", message=r"permit\.api\.\w+\(\) is deprecated", category=DeprecationWarning)`.

    These filters match nothing in permit 4.0.0, which removes what they silence: delete them
    once the code is migrated.

## Other fixes you may notice

These need no code change unless your code worked around the old behaviour, but results or
messages can differ from 2.x:

- `bulk_check()` honours a per-check `context`, and `filter_objects()` passes your context through.
  Context-dependent (ABAC) checks were evaluated against an empty context, so decisions can change.
- `UserInput` accepts `first_name` and `last_name`, which were silently dropped from every check.
- A non-200 response from the PDP raises `PermitConnectionError` with the status code and the
  response body, not "cannot connect to the PDP container", so a rejected API key reads as one.
  Code that matches the old message text needs updating.
- `permit.pdp_api.*` calls honour `pdp_timeout`.
- The blocking client works when called inside a running event loop; 2.x raised
  `RuntimeError: This event loop is already running`.
- `users.sync()` no longer removes `key` from the dict you pass, a path that always returned 422.
- On the blocking `permit.sync.Permit`, the flat `permit.api` methods (D2) sent their request and
  then raised `ValueError: a coroutine was expected`, so a write such as `assign_role()` took
  effect before the error. In 3.0 they return the result. Remove any `except ValueError` added
  around them.
- With `proxy_facts_via_pdp`, `tenants.bulk_create()` and `tenants.bulk_delete()` go to the PDP's
  `/facts/bulk/tenants`; 2.x sent them to its users endpoint.
- `resource_instances.list(detailed_key=...)` works; 2.x raised `TypeError` on the boolean.
  permit 3.x deprecates the argument and 4.0.0 removes it: use `list_detailed()` (R4).
- The `tests` package is no longer installed into your site-packages next to `permit`.
- From 3.1.0, a `pdp` or `api_url` that holds an `@`, as a URL with a user name or password
  does, or that does not parse as a URL, makes every request to it raise `ValueError` before
  anything is sent. The message names the setting and never shows the URL. Before, aiohttp
  raised a `ValueError` of its own for a well-formed `http` or `https` URL with a user name or
  password. Some of the other forms raised `PermitConnectionError`: the decision queries
  (`check()`, `bulk_check()` and the others) for a URL that does not parse, and every request
  for a URL with credentials whose scheme is not `http` or `https`. Where your code catches
  `PermitConnectionError` for a misconfigured `pdp` or `api_url`, catch `ValueError` too, or
  fix the setting (see
  [Server URLs](https://github.com/permitio/permit-python#server-urls) in the README).
- From 3.2.0, a 404 or 409 whose body is a plain `{"detail": "<text>"}` raises
  `PermitNotFoundError` or `PermitAlreadyExistsError`, not the base `PermitApiError`.
  Examples: `environments.get_copy_result()` for a task this environment did not start,
  `tenants.delete_tenant_user()` for a user with no role or membership in the tenant, and
  `pdps.refresh()` for an environment with no PDP configuration. `code` is `NOT_FOUND` or
  `DUPLICATE_ENTITY`, and `id` is the `X-Request-ID` header. A 404 whose body is exactly
  `{"detail": "Not Found"}` still raises `PermitApiError`. Check two kinds of code: an
  `except PermitNotFoundError` or `except PermitAlreadyExistsError` block now catches these,
  and an `except PermitApiError` block that checks `status_code == 404` or `409` no longer
  runs for them when an `except` for the typed error comes before it.

## Staying on 2.x for now

If you can't move to 3.0.0 yet, you can still clear the dependency advisories 3.0.0 fixes, as
long as you run Python 3.10 or later. permit 2.8.3 allows `aiohttp>=3.12.14,<4` and
`httpx>=0.24.1,<1`, and no httpx release in that range blocks anyio 4.14.2 (httpx 0.25.1 and
later don't cap anyio; 0.24.x and 0.25.0 reach it through httpcore, which allows anyio below 5).
Add these to your own requirements, constraints or lock file:

```text
permit==2.8.3
aiohttp>=3.14.3          # CVE-2026-69244 and older aiohttp advisories
anyio>=4.14.2            # CVE-2026-63374
h11>=0.16.0              # CVE-2025-43859
pydantic>=2.4.2          # CVE-2024-3772 (or pydantic>=1.10.13,<2 on pydantic 1)
```

**On Python 3.8 or 3.9 this is not possible.** aiohttp 3.14.3 and anyio 4.14.2, the first fixed
releases, both require Python 3.10. `h11>=0.16.0` and the pydantic floor still
install. Until you move to Python 3.10, the advisories give these workarounds:

- CVE-2026-69244 is in aiohttp's C response parser. Setting `AIOHTTP_NO_EXTENSIONS=1` makes
  aiohttp use its Python parser, which is not affected.
- CVE-2026-63374 is in anyio's TLS host name handling. permit never imports httpx or anyio, so it
  concerns only your own code that connects with anyio; the advisory's workaround is to encode
  host names with the `idna` package before connecting.

Security scanners keep reporting both findings until you upgrade Python. permit 2.8.3 itself
needs Python 3.9, because its aiohttp floor does; on 3.8, pip installs an older 2.x release.

## Migrate with an AI agent

The
[`permit-python-3-migration`](https://github.com/permitio/permit-python/tree/main/skills/permit-python-3-migration)
skill walks an AI agent, such as Claude Code, through this guide: it checks your Python version
and stops before editing anything if the project still allows or runs on 3.8 or 3.9, scans the
project, updates the dependencies, applies the mechanical edits, brings every judgement call to
you, and runs your tests, type checker and linter.

To install it:

- copy the `skills/permit-python-3-migration` folder from this repository into your project's
  `.claude/skills/` directory (or `~/.claude/skills/` for every project); or
- download `permit-python-3-migration.skill` from the
  [3.0.0 release](https://github.com/permitio/permit-python/releases) and unzip it there. The
  file is a zip archive of the same folder.

Then ask the agent to upgrade permit to 3.0.0, or run `/permit-python-3-migration` in Claude Code.
The skill's scanner is read-only and runs on its own:

```bash
python3 .claude/skills/permit-python-3-migration/scripts/scan.py . --json
```

For the upgrade from 3.x to 4.0.0, use the `permit-python-4-migration` skill (see
[Migrate to 4.0 with an AI agent](#migrate-to-40-with-an-ai-agent)).
