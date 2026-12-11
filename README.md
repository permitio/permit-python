![Python.png](https://raw.githubusercontent.com/permitio/permit-python/main/imgs/Python.png)
# Permit.io Python SDK

Python SDK for interacting with the Permit.io full-stack permissions platform.

## Installation

```py
pip install permit
```

permit requires Python 3.11 or later, and CI tests it on Python 3.11 to 3.14. On Python 3.10,
pip keeps installing permit 3.0.1, the last release that supports 3.10.

## Documentation

[Read the documentation at Permit.io website](https://docs.permit.io/sdk/python/quickstart-python)

The [API reference](https://permitio.github.io/permit-python/) documents every public class
and method of the SDK, and the models they take and return.

## Upgrading from 2.x

permit 3.0.0 requires Python 3.10 or later and raises the minimum versions of its dependencies.
The [migration guide](https://github.com/permitio/permit-python/blob/main/MIGRATION.md) lists
every breaking change, who it affects and what to change. To have an AI agent such as Claude Code
do the upgrade, use the
[permit-python-3-migration skill](https://github.com/permitio/permit-python/tree/main/skills/permit-python-3-migration).

## Connections

Both clients keep the HTTP connections they open and reuse them for their next requests, so a
request does not pay for a new connection, and a TLS handshake, each time. A client keeps one
pool of connections for the Permit API and one for the PDP, opened by its first request.

### The async client

`permit.Permit` keeps its pools per event loop it is used on, each opened by the first
request from that loop.

```py
async with Permit(token="<YOUR_API_KEY>") as permit:
    allowed = await permit.check("alice", "read", "document")
```

- `await permit.close()` closes the connections, as leaving the `async with` block does.
  Calling it again does nothing more, and the client stays usable: a request sent after it
  opens new connections.
- A client you never close leaves nothing open when its loop shuts down through
  `asyncio.run()`, `asyncio.Runner` or anything else that shuts down the loop's async
  generators before closing it: the client's connections on that loop are closed then. A
  client that is garbage collected while its loop runs closes its connections on that
  loop. As the interpreter exits, the client closes what is still open, so aiohttp reports
  no unclosed session.
- If you drive an event loop yourself, run `await permit.close()` on it before you close it.
  A loop closed with `loop.close()` alone cannot close its connections any more: they stay
  open until the client's next request, from any loop, lets the garbage collector free
  them, and Python reports each one with a `ResourceWarning`. Python's default warning
  filters hide it, but a test suite that turns warnings into errors, such as pytest with
  `filterwarnings = error`, fails on it.
- Close the client once no request is in flight: a request in flight when `close()` runs
  fails.

### The blocking client

`permit.sync.Permit` runs its calls on an event loop in a background daemon thread of its
own, which it starts on its first call. Calls from every thread that uses the client are
handed to that thread and waited for, so they share the client's connections.

```py
from permit.sync import Permit

with Permit(token="<YOUR_API_KEY>") as permit:
    allowed = permit.check("alice", "read", "document")
```

- `permit.close()` waits for the calls other threads have in flight, closes the connections
  and stops the thread, as leaving the `with` block does. A call or a `close()` another
  thread makes meanwhile waits for it to finish. Calling it again does nothing more, and the
  client stays usable: its next call starts a new thread and opens new connections.
- A client you never close is cleaned up when it is garbage collected, or as the
  interpreter exits. The thread never holds up the exit.
- Do not call the blocking client from code that runs on its own background thread, such as
  a callback scheduled on its loop: such a call, and `close()`, raise `RuntimeError` rather
  than wait for themselves.

### Both clients

- With `proxy_facts_via_pdp` on, `wait_for_sync()` yields a client that uses the connections
  of the client it is called on, and on the blocking client its thread too. That client's
  `close()` closes them; the yielded one's `close()` does nothing. With it off, the default,
  `wait_for_sync()` logs a warning and yields the client itself, whose `close()` closes them.
- A child process made by `fork()` leaves the connections it inherits to its parent, and
  opens its own; the blocking client starts a thread of its own in the child.
- The number of connections open at once is not capped, as before. A connection idle for 4
  seconds is closed rather than used again, so the client stops using it before a server
  with a common idle timeout, such as uvicorn's or Node's 5 seconds, closes it. A connection
  that brought a 5xx answer is closed too, since a server may close it after the error
  without saying so.
- A server, or a proxy in between, that closes idle connections sooner, or closes one for
  another reason such as a restart, may close a connection just as a request goes out on it.
  The PDP's decision queries (`check()`, `bulk_check()`, `filter_objects()`, `check_url()`,
  `check_all_tenants()`, `authorized_users()`, `get_user_permissions()` and
  `get_user_tenants()`) are then sent again, once, within what is left of their timeout,
  and so are GET, PUT and DELETE requests, which aiohttp sends again itself. A POST or PATCH
  of `permit.api` or `permit.elements`, such as a create, or a facts write sent through the
  PDP, is not sent again: it raises `PermitConnectionError`, and the server may have
  applied it, as with any connection that breaks during a request. Read the object back
  before you send the request again.
- Under steady traffic, a client keeps sending its requests over the connections it has
  open, to the server instances it first reached. A PDP scaled out behind a Kubernetes
  Service, or another load balancer that places connections rather than requests, gets
  requests from an existing client once that client's connections have been idle long
  enough to be closed, as above, or a burst of concurrent requests opens new ones. Before
  3.1.0, each request opened a connection of its own, which the load balancer placed. A
  load balancer that places each request, such as an HTTP ingress or a service mesh proxy,
  is not affected.

### Server URLs

`api_url` (default `https://api.permit.io`) is where the client sends its Permit API and
Elements requests, and `pdp` (default `http://localhost:7766`) where it sends the PDP's
decision queries and `permit.pdp_api`. The facts requests go to `pdp` with
`proxy_facts_via_pdp` on, and to `api_url` otherwise.

```py
permit = Permit(token="<YOUR_API_KEY>", pdp="http://localhost:7766")
```

- The SDK authenticates with the API key, which it sends in each request's `Authorization`
  header, and cannot send a user name or password in a URL. An `api_url` or `pdp` that holds
  an `@`, as `https://user:password@host` does, or that does not parse as a URL, is
  refused: the client is still created, but every request to it raises `ValueError` before
  anything is sent. The message names the setting and never shows the URL:

    ```text
    pdp holds an '@', which in a URL marks a user name or password, so the SDK sent no
    request. The SDK authenticates with the API key and cannot send credentials in a URL.
    Set pdp to the server's URL with no user name or password in it.
    ```

    The message for a URL that does not parse says that instead, and gives the setting's
    default as an example.

- The `@` counts wherever it is, since a parser can read the credentials as something else:
  `http://user:12345/x@host` parses as host `user` and port 12345.
- The client's start-up line, logged at DEBUG, and the warning for `proxy_facts_via_pdp` with
  the cloud PDP show such a URL as `<url with credentials hidden>`.
- A traceback that shows each frame's values, as loguru's `diagnose=True` and error trackers
  that record local variables do, does not show such a URL in the SDK's frames: a request
  raises the `ValueError` before any of them holds the URL. `repr()` and `str()` of the
  `PermitConfig` show such a URL as `<url with credentials hidden>` too. Your application's
  frames still show it wherever they hold it as text, such as a variable you read it into.
  The config's `pdp` and `api_url` attributes hold it as given, so a tool that reads an
  object's attributes, rather than its `repr()`, can show it.
- Before 3.1.0, such a URL reached aiohttp. For a well-formed `http` or `https` URL, aiohttp
  raised a `ValueError` of its own, so a handler for that still catches this one. Some of
  the other forms raised `PermitConnectionError`, and now raise this `ValueError` too.

### Timeouts

`api_timeout` and `pdp_timeout` cap how long a request may take, in seconds, from its start,
connecting included, to the end of its answer. `api_timeout` applies to the Permit API,
Elements and the facts requests sent through the PDP, and `pdp_timeout` to the PDP's
decision queries and `permit.pdp_api`. Without them, a request may take up to aiohttp's
default of five minutes.

```py
permit = Permit(token="<YOUR_API_KEY>", api_timeout=10, pdp_timeout=2)
```

- A request that takes longer raises `PermitConnectionError`, as an unreachable server does.
  Its message names the request and the timeout, and the SDK logs it at ERROR. The error is
  an `asyncio.TimeoutError` too, as the bare timeout that such a request raised before 3.1.0
  was, so a handler written for that still catches it. Its cause (`__cause__`) is aiohttp's
  `asyncio.TimeoutError`, and its `original_error` is `None`: that attribute holds only an
  `aiohttp.ClientError`. To tell a timeout from another connection failure, test
  `isinstance(error.__cause__, asyncio.TimeoutError)`. The test also holds for aiohttp's own
  timeout errors, such as a connect timeout, whose `PermitConnectionError` is not itself an
  `asyncio.TimeoutError`, as before 3.1.0.
- A timeout you set around a call yourself, such as `asyncio.wait_for()`, still raises
  `asyncio.TimeoutError`.

### Trusted certificates

Both clients verify the certificate of every HTTPS server they connect to against Python's
default certificate store. To trust other certificates, pass an `ssl.SSLContext` as
`ssl_context`. Every HTTPS connection the client opens then uses it: to the Permit API,
Elements, the PDP's decision routes and its API, and the facts requests sent through the PDP.

```py
import ssl

import certifi

# certifi's CA bundle in place of Python's default store, for a Python whose store is
# empty or out of date:
context = ssl.create_default_context(cafile=certifi.where())

# A private CA as well, for a PDP or a proxy whose certificate it signed. The same context
# verifies the Permit API, so keep the public CAs in it:
context.load_verify_locations(cafile="/path/to/private-ca.pem")

permit = Permit(token="<YOUR_API_KEY>", ssl_context=context)
```

- Without `ssl_context`, the client uses aiohttp's default context, which trusts Python's
  default certificate store: the file and the directory OpenSSL was built with
  (`python -c "import ssl; print(ssl.get_default_verify_paths())"` shows them) and, on
  Windows, the system's certificate store. Some Python builds, such as the python.org
  installers for macOS, leave that store empty until you run their
  `Install Certificates.command`.
- `ssl.create_default_context(cafile=...)` trusts only the certificates in the file it is
  given. Setting the `SSL_CERT_FILE` environment variable alone replaces the default file but
  not the default directory: the certificates in OpenSSL's default directory stay trusted. To
  trust only the certificates you choose, build the context from them.
- The context must be a client context that verifies the server's certificate and hostname.
  One made for servers (`ssl.PROTOCOL_TLS_SERVER`), and one whose `verify_mode` is
  `ssl.CERT_NONE` or whose `check_hostname` is False, is rejected when the configuration is
  created and when a client, or an API object or enforcer on its own, is built from it.
- The client uses the context as given, without copying it, and does not check it again
  after it is built.
- A configuration that holds a context cannot be pickled or deep-copied, because an
  `ssl.SSLContext` cannot. Build the context in each process.
- certifi is not a dependency of permit: install it to use it.
- A URL that starts with `http://`, such as the default `pdp`, opens no TLS connection.

## Authorization decisions

`check()` returns True only when the PDP answers `"allow": true`, and False only when it
answers `"allow": false`. `bulk_check()` and `filter_objects()` read each decision the same
way, and need one per query, in query order. A 200 answer that holds anything else raises
`PermitConnectionError`, as an error status or an unreachable PDP does: an `allow` such as
`"false"`, `1` or null, a missing `allow`, a body that is not a JSON object, or a decision list
of the wrong length. It is never read as allowed, or as denied. That includes the empty
decision list a container PDP older than 0.9.0 answers when its policy engine gives no bulk
result, for example before its policy has loaded: `bulk_check()` and `filter_objects()` raise
for it, and the error says to check the PDP's logs. `authorized_users()`,
`get_user_permissions()` and `get_user_tenants()` raise it for an answer that does not have the
shape they return. The SDK logs such an answer at ERROR, with every API key replaced, cut to
1,000 characters.

`check_url()` reads its decision as `check()` does. It asks whether a user may send an HTTP
request to a URL in a tenant:

```py
await permit.check_url("alice", "GET", "https://app.example.com/documents/1", "default")
```

The PDP finds the URL mapping rule that matches the method and the full URL, and decides
whether the user may perform the rule's action on the rule's resource in the tenant. Mapping
rules belong to the environment's proxy configs, which you set up in Permit. When no rule
matches, the answer is False. Only the container PDP serves this query: the cloud PDP answers
404, which the SDK raises as a `PermitConnectionError` that says so. The blocking client has
the same method.

`check_all_tenants()` takes what `check()` takes, and returns the tenants in which the user
may perform the action on the resource, as `TenantDetails` objects with a `key` and
`attributes`:

```py
tenants = await permit.check_all_tenants("alice", "read", "document")
```

The PDP makes the `check()` decision in each tenant in turn, so a tenant in the resource is
ignored. It reads each decision as `check()` does: an entry whose `allow` is false is left
out, and an answer it cannot read raises `PermitConnectionError` rather than returning part of
the list, or an empty one. A PDP whose policy has not loaded yet, or that cannot read its
policy engine's answer, answers an empty list itself, as `check()` returns False then. Only the
container PDP serves this query: the cloud PDP answers 404, which the SDK raises as a
`PermitConnectionError` that says so. On the cloud PDP, `get_user_permissions()` with no
`tenants` filter lists the user's permissions in every tenant instead. The blocking client has
the same method.

## Keys and ids

Pass keys and ids unencoded: the SDK percent-encodes each one it puts in a request's URL path.
From 3.1.0, every method that does raises `ValueError`, before anything is sent, for a key or
id that is empty, `.` or `..`, or has a `/`, `?`, `#`, `%`, `\` or control character. A key
encoded with `urllib.parse.quote()`, which 3.0.x accepted, is refused when the encoding added
a `%`.

## Groups

`permit.api.groups` manages groups. A group is a resource instance, of the `group` resource
type unless you name another, whose members inherit the roles granted to the group:

```py
groups = permit.api.groups
await groups.create({"group_instance_key": "engineering", "group_tenant": "default"})
await groups.assign_user("engineering", "alice", tenant="default")
await groups.assign_role(
    "engineering",
    {"role": "editor", "resource": "document", "resource_instance": "readme", "tenant": "default"},
)
# Allowed once the PDP has the change, if the editor role grants "edit" on documents:
await permit.check("alice", "edit", {"type": "document", "key": "readme", "tenant": "default"})
```

- A role granted to a group is a resource role on one resource instance. Members get it
  through ReBAC role derivation over the group instance, so `permit.check()` allows it on
  that instance. It is not a tenant-wide (RBAC) role.
- Every method but `list()` and `create()` takes the group first, as `group_instance_key`:
  the group's instance id, `"<type>:<key>"` such as `"group:engineering"` or
  `"team:engineering"`, or the key alone (`"engineering"`), which finds only groups of the
  `group` resource type. Pass keys as they are: the SDK percent-encodes them. A key that is
  empty, `.` or `..`, or has a `/`, `?`, `#`, `%`, `\` or control character, raises
  `ValueError` before anything is sent.
- `assign_group("group:leads", {"group_instance_key": "engineering"})` makes the members of
  `leads` members of `engineering`, so they get the roles granted to `engineering`. The
  members of `engineering` get nothing from `leads`. `remove_group()` undoes it. Both groups
  must be of the same resource type, and the second argument names its group by instance id
  or by key alone, never `"<type>:<key>"`.
- The other methods are `list()`, `get()`, `delete()`, `remove_user()` and `remove_role()`.
  The blocking client, `permit.sync.Permit`, has the same methods.

## Tenant membership

`permit.api.tenants.create_user("acme", {"key": "alice"})` creates the user as a member of the
`acme` tenant, with no role there. Any `role_assignments` in the user data are granted as
`permit.api.users.create()` grants them, each in the tenant it names. It fails with
`PermitAlreadyExistsError` (409) when a user with that key already exists, so give an existing
user a role in the tenant with `permit.api.users.assign_role()` instead. The request always
goes to the Permit REST API, even with `proxy_facts_via_pdp`, and needs an environment-level
API key, or a broader key with the SDK's API context set to the environment.
`permit.api.tenants.delete_tenant_user()` removes a user from a tenant, with or without a role
there: their tenant-level roles, their roles on the tenant's resource instances and their
membership. It answers 404 when the user has none of these in the tenant. Once the user has no
role and no membership in any tenant, the API deletes the user.

`permit.get_user_tenants("alice")` asks the PDP for the tenants in which the user has a
tenant-level role, as `TenantDetails` objects with a `key` and `attributes`. Membership
without a role, such as `create_user()` creates, is not listed. The container PDP and the
cloud PDP both serve this query. Both methods are on the blocking client too.

## User permissions with context

`permit.get_user_permissions("alice", context={"ip": "10.0.0.1"})` sends the context with the
query, for ABAC policies to read. It is merged over the context store's base context, as
`permit.check()` merges it. A call without `context` sends no context, as in 3.0, so the base
context is not sent either; pass `context={}` to send the base context alone. The blocking
client takes the same argument.

## Detailed lists

`list_detailed()` on `permit.api.role_assignments`, `permit.api.resource_instances` and
`permit.api.relationship_tuples` takes the filters of that API's `list()`, as keyword
arguments, and returns one page of results with the total count:

```py
page = await permit.api.role_assignments.list_detailed(user_key="alice", tenant_key="default")
for assignment in page.data:
    print(assignment.role.name, assignment.tenant.name, assignment.user.email)
```

- A role assignment comes with its role, user and tenant, and the resource instance of a
  resource role, as objects with their names and attributes where `list()` gives their keys.
- A resource instance comes with `relationships`, the relationship tuples whose subject or
  object it is. Its `search_key` matches an instance key or id exactly, where `list()` also
  matches part of a key.
- A relationship tuple comes with `subject_details`, `relation_details`, `object_details` and
  `tenant_details`, which `list()` leaves empty.

They need the API key `list()` needs: an environment-level key, or a broader key with the
SDK's API context set to the environment. The blocking client has the same methods.

## PDP data refresh

`permit.api.pdps.refresh()` makes every PDP connected to the environment fetch all of its
authorization data from Permit again now, instead of at its next periodic update, for
example after data the PDPs decide on changed in an external data source:

```py
refreshed = await permit.api.pdps.refresh(reason="nightly import")
print(refreshed.update_id, refreshed.pdp_ids)
```

- It returns once Permit has triggered the refresh, not once the PDPs have finished it, so
  a check sent right after it may still be answered from the old data.
- `reason` is optional, at most 512 characters, and shows in the PDPs' logs.
- It needs an environment-level API key with write or admin access, or a broader key with
  the SDK's API context set to the environment. The API rejects a read-only key with 403,
  and answers 404 for an environment with no PDP configuration.
- `permit.api.pdps.refresh_pdp(pdp_id)` refreshes the PDPs of one PDP configuration, by its
  id: one of the `pdp_ids` that `refresh()` returns. It takes the same `reason`, and a
  `shard_id` keyword to refresh one shard of a sharded PDP. It needs the same key, and the
  API answers 404 for an id that is not a PDP configuration of the environment.

## Environment copy tasks

`permit.api.environments.copy()` holds its request open until the copy ends, which can take
longer than an HTTP request lasts for a large environment. `copy_async()` takes the same
arguments, starts the copy as a task and returns it; `get_copy_result()` reports on the task,
through the project and environment the copy was started from:

```py
task = await permit.api.environments.copy_async(
    "my-project", "production", {"target_env": {"new": {"key": "staging", "name": "Staging"}}}
)
while task.status == "processing":
    task = await permit.api.environments.get_copy_result(
        "my-project", "production", task.task_id, wait=30
    )
if task.status == "success":
    print(task.result.key)
else:
    print(task.status, task.error)
```

- The status is `processing` until the copy ends, then `success`, with the target
  environment in `result`, or `failure`, with the API's error details in `error`. A failed
  copy is returned, not raised.
- `wait`, a keyword argument of both methods, makes the API wait up to that many seconds,
  at most 60, for the copy to end before it answers. Without it the API answers at once.
  Keep it below `api_timeout`, if you set one.
- Both need a project-level API key, or an organization-level one, as `copy()` does. The
  API checks the key's permissions on the target on every call, and answers 404 for a task
  that was not started from the environment it is asked through, which the SDK raises as a
  `PermitNotFoundError`. A 404 whose body is exactly `{"detail": "Not Found"}` stays a
  `PermitApiError`: it is FastAPI's default 404 body, which an unknown route gets, such as
  from a wrong `api_url`, and so does a route that answers 404 without a message. The
  blocking client has the same methods.

## User attributes

`permit.api.user_attributes` manages the attributes defined on users, which ABAC policies
read: each one's key, type and description. The values a user has for them are part of the
user, in the `attributes` that `permit.api.users` sets.

```py
attributes = permit.api.user_attributes
await attributes.create({"key": "department", "type": "string"})
await attributes.update("department", {"description": "The team the user works in"})
print([attribute.key for attribute in await attributes.list()])
await attributes.delete("department")
```

- `get()`, `update()` and `delete()` take the attribute's key or id. One that is empty, `.`
  or `..`, or has a `/`, `?`, `#`, `%`, `\` or control character, raises `ValueError`
  before anything is sent. `update()` sends only the fields you set. Setting `description`
  to `None` clears it; `type` cannot be cleared.
- The API keeps the users' attributes on the built-in `__user` resource, so the methods take
  and return the resource attribute models: `ResourceAttributeCreate`,
  `ResourceAttributeUpdate` and `ResourceAttributeRead`. `permit.api.resource_attributes`
  manages the attributes of the other resources.
- They need an environment-level API key, or a broader key with the SDK's API context set to
  the environment. The blocking client has the same methods.

## Replacing roles in bulk

`permit.api.roles.bulk_replace()` creates or replaces roles in one request. A role that does
not exist, by its `key` and `resource`, is created; one that exists is replaced by the
definition you pass, so one that leaves out `permissions` loses the actions it grants, though
not its action groups. The exception is `extends`: a role whose definition leaves it out, or
sets it to `None`, keeps the roles it extends now, and `"extends": []` removes them. It returns
the roles created and the roles replaced, a tenant role by its key and a resource role as
`"<resource>#<role>"`:

```py
report = await permit.api.roles.bulk_replace(
    [
        {"key": "auditor", "name": "Auditor", "permissions": ["document:read"]},
        {"key": "editor", "name": "Editor", "resource": "document", "permissions": ["edit"]},
    ]
)
print(report.created, report.updated)
```

It needs an environment-level API key, or a broader key with the SDK's API context set to the
environment. The blocking client has it too.

## Updating a user invite

`permit.api.user_invites.update(user_invite_id, user_invite_data)` changes a user invite. The
API requires every field of the invite (`key`, `status`, `email`, `first_name`, `last_name`,
`role_id`, `tenant_id` and `resource_instance_id`), so pass the fields you keep with the ones
you change. An invite that lacks one raises pydantic's `ValidationError` before anything is
sent.
It needs an environment-level API key, or a broader key with the SDK's API context set to the
environment, and goes to the Permit REST API even with `proxy_facts_via_pdp`. The blocking
client has it too.

## Elements login

`permit.elements.login_as(user, tenant)` returns the login ticket, a `UserLoginAsResponse`.
Your backend's login route returns the part of it that the frontend's
[Elements login method](https://docs.permit.io/embeddable-uis/element-login/) reads:

- `LoginMethod.cookie`: a redirect to `ticket.redirect_url`.
- `LoginMethod.bearer` and `LoginMethod.header`: `ticket.content`, as JSON.
- `LoginMethod.supportsPrivateBrowser`: `{"url": ticket.element_bearer_token}`, as JSON.

```py
ticket = await permit.elements.login_as(user_key, tenant_key)
private_browser_login = {"url": ticket.element_bearer_token}
```

- `element_bearer_token` is a `str`, or `None` when the API sends none.
- `repr()` and `str()` of the ticket leave out `token`, `element_bearer_token`,
  `redirect_url` and `content`: each of them logs the user in.
- The API answers a refused login, such as one with a read-only API key, with status 200:
  `error` and `error_code` are set and `token` is `None`. The SDK returns that ticket as it
  is. The blocking client returns the same model.

## Access requests (early access)

`permit.api.access_requests` files and reviews access requests: a user asks for a role, and a
reviewer approves the request, which assigns the role, or denies it. The routes are early
access, so the API may change. Each request is filed through a Permit Elements element, and
every call acts as one user in one tenant, which keyword arguments name, by key or id:

```py
access_requests = permit.api.access_requests
filed = await access_requests.create(
    {"access_request_details": {"tenant": "acme", "role": "auditor"}, "reason": "Audit"},
    elements_config_key="approvals",
    user_key="alice",
    tenant_key="acme",
)
# bob reviews in the same tenant; approving assigns alice the auditor role there.
await access_requests.approve(
    filed.id,
    {"reviewer_comment": "Welcome"},
    elements_config_key="approvals",
    user_key="bob",
    tenant_key="acme",
)
```

- The API decides what a call may do from the roles the user has in the tenant and the
  permission levels the element gives those roles, as the element's own interface would:
  who may file a request, who sees which requests in `list()`, and who may review one. No
  one may approve or deny a request they filed.
- `list()` sends a filter (`status`, `role`, `resource`, `resource_instance`) only when you
  give one. The other methods are `get()` and `deny()`, for a reviewer; `cancel()`, which
  only the requester may call; and `update_reviewer()`, which changes the role a pending
  request asks for. The request id they take is a UUID, such as the `id` that `create()`
  returns.
- `elements_config_key`, `user_key` and `tenant_key` each take a UUID, or a string of only
  letters, digits and `|@+-._` other than `.` and `..`. Any other value, such as one with a
  `/`, could make the request act as another user, so it raises pydantic's `ValidationError`
  before anything is sent.
- They need an environment-level API key, or a broader key with the SDK's API context set to
  the environment, and always go to the Permit REST API, even with `proxy_facts_via_pdp`.
  The blocking client has the same methods.

## Access requests and operation approvals as an Elements login (early access)

`permit.elements` also acts as the user of an Elements login, through the routes an element's
own interface calls. Each method takes the user's Elements token, the `element_bearer_token`
of the ticket `login_as()` returns, and sends it in place of the API key, so the API decides
what the call may do from that user's roles in the tenant of the login. Operation approvals
have no other route: a user asks to perform an operation on a resource instance, and a user
who holds the resource's reviewer role there approves or denies it.

```py
alice = await permit.elements.login_as("alice", "acme")
filed = await permit.elements.create_access_request(
    {"access_request_details": {"tenant": "acme", "role": "auditor"}},
    elements_config_key="approvals",
    elements_token=alice.element_bearer_token,
)
bob = await permit.elements.login_as("bob", "acme")
await permit.elements.approve_access_request(
    filed.id,
    {"reviewer_comment": "Welcome"},
    elements_config_key="approvals",
    elements_token=bob.element_bearer_token,
)
```

- Access requests: `list_access_requests()`, `get_access_request()`,
  `create_access_request()`, `approve_access_request()`, `deny_access_request()`,
  `cancel_access_request()` and `update_access_request_reviewer()`.
- Operation approvals: `list_operation_approvals()`, `get_operation_approval()`,
  `create_operation_approval()`, `approve_operation_approval()`,
  `deny_operation_approval()`, `cancel_operation_approval()` and
  `update_operation_approval_reviewer()`.
- Neither list is limited to the requests filed through the element: `list_access_requests()`
  takes `tenant`, `status`, `role`, `resource` and `resource_instance` filters, and
  `list_operation_approvals()` lists the approvals that the user may review. A filter is sent
  only when you give one.
- The client does not keep the token. It goes in the `Authorization` header, and while a call
  runs, the SDK's log records and the exceptions it raises show `[REDACTED]` in its place, as
  for the API key. A token shorter than 12 characters, or with a space, a control character
  or a character outside ASCII, raises pydantic's `ValidationError`, which does not show it,
  before anything is sent. A traceback that shows each frame's values (loguru's
  `diagnose=True`, error trackers that record local variables) still shows it, as the
  method's argument.
- `elements_config_key` takes the same keys and ids as above. The SDK's API context must be
  the environment of the login; the API key is used only to look that environment up. The
  requests go to the Permit REST API, even with `proxy_facts_via_pdp`. The blocking client has
  the same methods.

## Read-your-writes through the PDP

With `proxy_facts_via_pdp=True`, the facts methods of `permit.api`, those of its `users`,
`tenants`, `role_assignments`, `resource_instances` and `relationship_tuples` APIs, send their
requests to the PDP, which forwards them to the Permit REST API. Only the container PDP serves
them: the cloud PDP answers 404, which the SDK raises as a `PermitApiError` that names the route
and says it needs the container PDP. A client created with `proxy_facts_via_pdp=True` and the
cloud PDP's address as `pdp` issues a `UserWarning` that says so. On some of these writes, the
PDP also waits until the change is in its own data before it answers, so that a check sent next
sees the change:

```py
permit = Permit(token="<YOUR_API_KEY>", pdp="http://localhost:7766", proxy_facts_via_pdp=True)
with permit.wait_for_sync(timeout=5) as synced:
    await synced.api.users.assign_role({"user": "alice", "role": "editor", "tenant": "default"})
# Allowed, if the editor role grants "edit" on documents:
await permit.check("alice", "edit", {"type": "document", "tenant": "default"})
```

The PDP waits on the writes of these methods only:

- `users.create()`, `users.update()`, `users.sync()`, `users.assign_role()` and
  `users.unassign_role()`;
- `tenants.create()`;
- `role_assignments.assign()` and `role_assignments.unassign()`;
- `resource_instances.create()` and `resource_instances.update()`;
- `relationship_tuples.create()`.

A PDP older than 0.9.1 does not wait on `users.unassign_role()` or
`role_assignments.unassign()`. The PDP forwards every other facts request without waiting,
reads included. These writes return before the PDP has the change, so a check sent right after
one may still see the old data:

- `users.delete()`, `users.bulk_create()`, `users.bulk_replace()` and `users.bulk_delete()`;
- `tenants.update()`, `tenants.delete()`, `tenants.delete_tenant_user()`,
  `tenants.bulk_create()` and `tenants.bulk_delete()`;
- `role_assignments.bulk_assign()` and `role_assignments.bulk_unassign()`;
- `resource_instances.delete()`, `resource_instances.bulk_replace()` and
  `resource_instances.bulk_delete()`;
- `relationship_tuples.delete()`, `relationship_tuples.bulk_create()` and
  `relationship_tuples.bulk_delete()`.

`tenants.create_user()` always goes to the API, so it does not wait either. A deprecated flat
method on `permit.api`, such as `permit.api.sync_user()`, waits when the method its warning
names does.

- How long the PDP waits is `facts_sync_timeout`, or the `timeout` of `wait_for_sync()` for
  the client it yields, sent as the `X-Wait-Timeout` header. With `0` the PDP does not wait:
  once it has handed the change on to its data updater, it answers with the write's own
  response, whatever the policy below. So a 2xx answer does not mean the PDP has the change,
  and a check sent next may still see the old data, such as a role just unassigned. A
  negative value makes the PDP wait without a limit, until `api_timeout` ends the request
  with a `PermitConnectionError`, though the write is done by then. With `None`, the default
  of `facts_sync_timeout`, the SDK sends no header, and the PDP waits its own default: 10
  seconds, unless its `PDP_LOCAL_FACTS_WAIT_TIMEOUT` sets another.
- `facts_sync_timeout_policy`, or the `policy` of `wait_for_sync()`, says what the PDP does
  when the time is up first: `"ignore"` answers with the write's own response, and `"fail"`
  answers 424, which the SDK raises as a `PermitApiError`. The write is done either way. A PDP
  0.9.17 or later also applies the policy when it cannot hand the change on, with `0` too.
- The blocking client, `permit.sync.Permit`, waits on the same methods.

## Type checking

The package ships a `py.typed` marker (PEP 561), so mypy, pyright, ty and IDEs check your
calls into the SDK against its type annotations. No pydantic mypy plugin is needed.

- The SDK's models are pydantic v1 models under both pydantic majors (with pydantic 2
  installed they come from `pydantic.v1`), and type checkers see them that way: use
  `.dict()` and `.json()` on them, not `.model_dump()`. permit 4.0 makes them pydantic 2
  models (see [Deprecations](#deprecations)).
- Methods that take a model also accept an equivalent dict, such as
  `permit.api.users.create({"key": "user"})`, and bulk methods take a list of either.
  The dict is still validated at runtime.
- Model constructors are typed by their fields, so a nested model field takes a model
  instance, not a dict:
  `ResourceCreate(key="doc", name="Doc", actions={"read": ActionBlockEditable()})`.
  pydantic accepts a nested dict there at runtime, but a type checker rejects it. To
  pass plain dicts, give the whole payload to the API method as a dict instead.
- The blocking client, `permit.sync.Permit`, is typed as blocking:
  `permit.api.users.get("user")` returns a `UserRead`, not a coroutine.

## Logging

The SDK logs with [loguru](https://github.com/Delgan/loguru) and logs nothing unless you
enable it in the `log` option:

```py
permit = Permit(token="<YOUR_API_KEY>", log={"enable": True, "level": "debug"})
```

- The SDK adds no loguru sink of its own. Its records go to the sinks your application has
  added, or to loguru's default stderr sink, in the format of those sinks.
- `"enable": False` (the default) calls loguru's `logger.disable("permit")`. `"enable": True`
  undoes that call, with `logger.enable("permit")`, only if an earlier client made it.
  Otherwise a `logger.disable()` your application made for `permit` or one of its modules
  still applies. When it does undo it, loguru's `logger.enable("permit")` also undoes your
  application's own `logger.disable("permit")`, every `logger.disable()` your application
  made for a `permit.*` module, before or since, and, for the SDK's records, an
  application-wide `logger.disable("")`. Make those calls after creating the clients if
  they must hold.
- `level` (default `"info"`) is the lowest severity the SDK logs. Its records below it never
  reach a sink. Your application's own records are not affected. The SDK logs its HTTP
  requests and the PDP's responses at `"debug"`. With `"enable": True`, for a level name
  loguru does not know, the SDK logs a warning that names it and uses `"info"`.
- `label` (default `"Permit"`) is put in square brackets before every message the SDK logs.
- `json` is deprecated and not applied, and permit 4.0 removes it: a client created with it
  warns (see [Deprecations](#deprecations)). For JSON output, give your application a
  serialized sink in place of loguru's default one: `logger.remove()`, then
  `logger.add(sys.stderr, serialize=True)`. Added next to the default sink, it prints every
  record a second time.
- loguru's logger is process-wide, so these settings are too: the client created last
  decides whether the SDK logs, and the last one created with `"enable": True` decides the
  level and the label, for every client in the process. `wait_for_sync()` builds a new
  client of the same class, but keeps the process's log settings as they are.
- The SDK replaces the API key of every client in the process, as given and in lower case,
  with `[REDACTED]` in:
    - the messages it logs;
    - the messages of the exceptions it raises, and the error bodies in them
      (`PermitApiError.details`);
    - the aiohttp response or error those exceptions carry (`original_error`, `response`,
      the cause), and the exceptions chained under that error (as a cause or a context, or
      as a member of an exception group) that aiohttp and the libraries it uses raised
      during the request: the request headers they keep, the request headers of the
      redirect responses in their `history`, and each error's arguments and attributes
      that are strings or bytes (such as its message), the response headers it keeps, and
      the URL of an invalid-URL error (`InvalidURL.url`, which then becomes a string).

    The SDK never changes an exception it did not raise during the request, such as one
    your application was handling when it called the SDK, which aiohttp keeps in its
    error's chain. If the key cannot be removed from the aiohttp error or an exception
    under it, or is still in one under it that the SDK leaves as it is (other than the one
    your application was handling), a `PermitConnectionError` carries a plain
    `aiohttp.ClientError` that says so in its place, as `original_error` and as the cause,
    and a `PermitApiError` for an error body that isn't JSON has no cause.

    It does not replace the key elsewhere: not in values that are neither text nor a URL,
    such as a parsed HTTP message; not in request URLs (`PermitApiError.request_url`, the
    `url` and `real_url` of a response or its `request_info`, the `url=` part of an aiohttp
    error's text); not in the headers or raw body of a response itself
    (`PermitApiError.response.headers`, a redirect response's `Location`,
    `await PermitApiError.response.text()`); and not in the values a traceback shows for
    each frame (loguru's `diagnose=True`, error trackers that record local variables), where
    the key is in the client's options and its request headers. A key shorter than 12
    characters is not replaced. The client's start-up line shows an `api_url` or `pdp` that
    holds an `@`, or does not parse as a URL, as `<url with credentials hidden>`: the
    requests refuse such a URL (see [Server URLs](#server-urls)).

- The SDK also replaces the user name and password of a URL in the messages it logs with
  `[REDACTED]`, as in `ftp://[REDACTED]@elsewhere.example/x`. aiohttp's error text and a
  response the SDK logs can each hold one, such as a redirect's `Location`. It takes them
  to be the text between `//` and the last `@` before the next `/`, `?`, `#` (where a
  URL's host ends), whitespace or double quote. A password that holds `/`, `?` or `#` as it
  is, not percent-encoded, is not recognised, and neither are credentials in a URL without
  `//`: the error records show them as written. The exceptions the SDK raises are not
  changed: their messages and the aiohttp errors they carry show such a URL as aiohttp gave
  it.

- `level` also takes a loguru severity number, such as `10` for DEBUG. An unknown name is
  warned about once per process.

## Deprecations

A future major release, permit 4.0, will remove the following. They still work in 3.x, and
each one but the old model names and the pydantic v1 models issues a `DeprecationWarning`
that says what to do instead.
Once 4.0.0 is released, the last 3.x minor version gets security fixes for 12 months after
4.0.0's release date, as the
[security policy](https://github.com/permitio/permit-python/blob/main/SECURITY.md#supported-versions)
says.

- **pydantic 1 support.** On pydantic 1, `import permit` warns once. Upgrade to pydantic 2.
  The SDK's models then come from `pydantic.v1`, so their methods stay the same, but
  invalid input raises `pydantic.v1.ValidationError` rather than `pydantic.ValidationError`.
  Catching `pydantic.v1.ValidationError` works under both majors in 3.x, but not in 4.0 (see
  the pydantic v1 models below). Until you upgrade, the warning filter
  `ignore:Support for pydantic 1:DeprecationWarning` silences the import warning.
- **The flat methods on `permit.api`**, such as `permit.api.get_user()`. Use the grouped
  APIs instead, such as `permit.api.users.get()`. Each flat method's warning names its
  replacement.
- **`permit.api.tenants.add_user()`**, an alias of `permit.api.tenants.create_user()`, added in
  3.1.0. It warns when called, and permit 4.0 removes it. The route creates the user, so
  `create_user()` is the name that says what it does.
- **The `detailed_key` argument of `permit.api.resource_instances.list()`**, which sends a
  query parameter the API has deprecated. Use `permit.api.resource_instances.list_detailed()`
  instead (see [Detailed lists](#detailed-lists)). Only a call that passes `detailed_key=True`
  or `detailed_key=False` warns.
- **`PermitException`.** Catch `PermitConnectionError` instead: it is the only exception the
  SDK raises that is a `PermitException`. permit 4.0 makes `PermitConnectionError` a direct
  subclass of `PermitError`, so handlers of `PermitError` or `PermitConnectionError` keep
  working. Importing `PermitException`, or reading `permit.PermitException` or
  `permit.exceptions.PermitException`, warns at that line when it runs. So does pickling or
  unpickling an instance of `PermitException` itself, not of `PermitConnectionError`: the
  pickle names the class, which permit 4.0 removes. Other later uses of an
  imported name do not. Type checkers flag it: mypy with `--enable-error-code deprecated`,
  pyright in strict mode, ty by default. `import permit` does not issue this warning. A star
  import of `permit` or `permit.exceptions` binds `PermitException`, so it warns once, at the
  star-import line, even where the code never uses the name; importing the names the code uses
  avoids it.
  Until you change the code, the warning filter
  `ignore:PermitException is deprecated:DeprecationWarning` silences it. Filters for the
  message of earlier releases, "Use PermitError instead", do not match it.
- **The `json` log setting (`log.log_as_json`).** The SDK does not apply it: its records
  take the format of your application's loguru sinks. Creating a client whose `log` settings
  set it, to `True` or `False`, warns at the line that creates the client, on both clients;
  the client `wait_for_sync()` yields does not warn again. Remove the setting. For JSON logs,
  replace loguru's default sink with a serialized one: `logger.remove()`, then
  `logger.add(sys.stderr, serialize=True)`. Until you change the code, the warning filter
  `ignore:log.log_as_json:DeprecationWarning` silences it.
- **Model names the API schema replaced.** The schema now names five OPAL data models
  `ConditionSetData`, `ResourceInstanceAttributeData`, `RoleData`, `TenantData` and
  `UserData`. Each replaces two old names, one with the prefix
  `DataGeneratorLibSchemasSchemaOpalData` and one with `PermitBackendSchemasSchemaOpalData`,
  such as `PermitBackendSchemasSchemaOpalDataRoleData`. The old names refer to the new
  classes, so `isinstance` checks keep matching. `PaginatedResultAccessRequestRead` stays as
  it was; the schema replaced it with `PaginatedResultAccessRequestList`, whose items are
  `AccessRequestList`. Import the new names instead. permit issues no warning for the old
  names.
- **pydantic v1 models.** permit 4.0 makes the SDK's models pydantic 2 models, and 3.x cannot
  warn about it. Invalid input then raises `pydantic.ValidationError`, which
  `except pydantic.v1.ValidationError` does not catch, and the v1 method names such as
  `.dict()` warn: use `.model_dump()` there. With pydantic 2 installed, catching
  `(pydantic.ValidationError, pydantic.v1.ValidationError)` works in 3.x and in 4.0. See D3 in
  [MIGRATION.md](https://github.com/permitio/permit-python/blob/main/MIGRATION.md#d3-in-40-the-sdks-models-become-pydantic-2-models).

By default, Python shows these warnings only when the code that triggers them is in
`__main__`, such as the script you run. pytest shows them in its warnings summary. To see
them elsewhere, such as in a web app, run Python with `-W default::DeprecationWarning` or
set the environment variable `PYTHONWARNINGS=default::DeprecationWarning`.

## Security

Report security issues privately, as the
[security policy](https://github.com/permitio/permit-python/blob/main/SECURITY.md) says.

## Contributing

See [CONTRIBUTING.md](https://github.com/permitio/permit-python/blob/main/CONTRIBUTING.md).
