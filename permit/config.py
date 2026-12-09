import ssl
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Literal

from permit.api.context import ApiContext
from permit.utils.http_sessions import require_verifying_client_context
from permit.utils.pydantic_version import PYDANTIC_VERSION
from permit.utils.sdk_logger import shown_url

if TYPE_CHECKING:
    # The v1 API is what runs under either pydantic major, so type-check against it.
    from pydantic.v1 import BaseModel, Field, validator
elif PYDANTIC_VERSION < (2, 0):
    from pydantic import BaseModel, Field, validator
else:
    from pydantic.v1 import BaseModel, Field, validator


class LoggerConfig(BaseModel):
    """Logging settings of the SDK.

    The SDK logs with loguru and adds no sink of its own: its records go to the loguru sinks
    the application has added, or to loguru's default stderr sink, in the format of those
    sinks. loguru's logger is process-wide, so these settings are too: the client created
    last decides whether the SDK logs, and the last one created with `enable` True decides
    the level and the label, for every client in the process.

    Whatever these settings, the SDK replaces the API key of every client in the process
    with `[REDACTED]` in the messages it logs, in the messages and error bodies of the
    exceptions it raises, and in the aiohttp objects those exceptions carry; the README
    lists what it does not cover. The client's start-up line shows an `api_url` or `pdp`
    that its requests refuse, one that may hold a user name or password, as
    `<url with credentials hidden>`. The other messages it logs have the user name and
    password of a URL replaced with `[REDACTED]`; the README lists the forms of URL that
    this does not recognise.
    """

    enable: bool = Field(
        default=False,
        description="Whether the SDK logs. False calls loguru's logger.disable('permit'), so "
        "nothing is logged. True undoes that call with logger.enable('permit') if an earlier "
        "client made it, and otherwise leaves loguru's switches alone, so a logger.disable() "
        "the application made for 'permit' or one of its modules still applies. When it does "
        "undo it, loguru also drops every logger.disable() set for 'permit' or one of its "
        "modules, and overrides an application-wide logger.disable('') for the SDK's records.",
    )
    level: str = Field(
        default="info",
        description="The lowest severity the SDK logs, such as 'debug', 'info', 'warning' or "
        "'error', in any case; 'warn' and 'fatal' are read as 'warning' and 'critical'. The SDK "
        "drops its records below it before they reach any sink. "
        "Read only when enable is True; for a name loguru does not know, the SDK logs a "
        "warning and uses 'info'.",
    )
    label: str = Field(
        default="Permit",
        description="Put in square brackets before the message of every record the SDK logs, "
        "as in '[Permit] ...'. An empty string adds nothing. Read only when enable is True.",
    )
    log_as_json: bool = Field(
        default=False,
        alias="json",
        description="Deprecated, not applied, and removed in permit 4.0. A client created with "
        "it set, to True or False, issues a DeprecationWarning at the line that creates it. The "
        "format of the SDK's records is that of the loguru sinks they reach. For JSON, the "
        "application replaces loguru's default sink with a serialized one: logger.remove(), "
        "then logger.add(sys.stderr, serialize=True).",
    )


class MultiTenancyConfig(BaseModel):
    """How resources without a tenant are assigned one."""

    default_tenant: str = Field(
        default="default",
        description="the key of the default tenant to be used "
        "if use_default_tenant_if_empty == True",
    )
    use_default_tenant_if_empty: bool = Field(
        default=True,
        description="whether or not the SDK should automatically associate a resource "
        "with the defaultTenant "
        "if the resource provided in permit.check() was not associated with a tenant "
        "(i.e: undefined tenant).",
    )


# The PermitConfig fields that hold a URL the SDK sends its requests to.
_URL_FIELDS = frozenset({"api_url", "pdp"})


class PermitConfig(BaseModel):
    """Configuration of the Permit SDK."""

    # A positional `...`, not `default=...`: type checkers take any `default=`
    # keyword as a default, so `PermitConfig()` without a token would pass them.
    # repr=False keeps the key out of repr() and str() of the config. Tracebacks that print
    # frame values, such as loguru's with diagnose=True, still show it in other values: the
    # options a client is created with, and the headers of its HTTP clients.
    token: str = Field(
        ...,
        repr=False,
        description="The token (API Key) used for authorization against the PDP "
        "and the Permit REST API.",
    )
    pdp: str = Field(
        default="http://localhost:7766",
        description="Configures the Policy Decision Point (PDP) url. The SDK authenticates "
        "with the API key and cannot send credentials in a URL: a pdp that holds an '@', as "
        "one with a user name or password does, or that does not parse as a URL, is accepted "
        "here, but every request to it raises ValueError before it is sent. repr() and str() "
        "of the config show such a pdp as '<url with credentials hidden>'.",
    )
    api_url: str = Field(
        default="https://api.permit.io",
        description="The url of Permit REST API. Like pdp, an api_url that holds an '@' or does "
        "not parse as a URL is accepted here, but every request to it raises ValueError before "
        "it is sent, and repr() and str() of the config hide it.",
    )
    log: LoggerConfig = Field(
        default=LoggerConfig(), description="the logger configuration used by the SDK"
    )
    multi_tenancy: MultiTenancyConfig = Field(
        default=MultiTenancyConfig(),
        description="configuration of default tenant assignment for RBAC",
    )
    api_context: ApiContext = Field(
        default=ApiContext(), description="represents the current API key authorization level."
    )
    api_timeout: int | None = Field(
        default=None,
        description="The timeout in seconds for requests to the Permit REST API, and for the "
        "facts requests sent through the PDP: from the start of a request to the end of its "
        "answer. A request that takes longer raises PermitConnectionError. None leaves "
        "aiohttp's default of 300 seconds.",
    )
    pdp_timeout: int | None = Field(
        default=None,
        description="The timeout in seconds for requests to the PDP, its decision queries and "
        "permit.pdp_api: from the start of a request to the end of its answer. A request that "
        "takes longer raises PermitConnectionError. None leaves aiohttp's default of 300 "
        "seconds.",
    )
    proxy_facts_via_pdp: bool = Field(
        default=False,
        description="Send the facts requests of permit.api, those of its users, tenants, "
        "role_assignments, resource_instances and relationship_tuples APIs, to the PDP, which "
        "forwards them to the Permit REST API. Only the container PDP serves them: the cloud "
        "PDP answers 404, which the SDK raises as a PermitApiError that says so, and a client "
        "created with pdp set to the cloud PDP's address issues a UserWarning. The PDP waits "
        "until it has the change before it answers on the writes of users.create(), "
        "users.update(), users.sync(), users.assign_role(), users.unassign_role(), "
        "tenants.create(), role_assignments.assign(), role_assignments.unassign(), "
        "resource_instances.create(), resource_instances.update() and "
        "relationship_tuples.create() only, for up to facts_sync_timeout seconds, or its own "
        "default when that is None. A PDP older than 0.9.1 does not wait on "
        "users.unassign_role() or role_assignments.unassign(). The PDP forwards every other "
        "facts request without waiting, such as users.delete(), tenants.update() and the bulk "
        "methods. tenants.create_user() always goes to the API.",
    )
    facts_sync_timeout: float | None = Field(
        default=None,
        description="With proxy_facts_via_pdp on, how many seconds the PDP waits for a facts "
        "write to reach its own data before it answers, sent as the X-Wait-Timeout header. With "
        "0 the PDP does not wait: once it has handed the change on to its data updater, it "
        "answers with the write's own response, whatever the policy, so a check sent next may "
        "still see the old data. A negative value makes the PDP wait without a limit, until "
        "api_timeout ends the request, though the write is done by then. None sends no header, "
        "so the PDP waits its own default: 10 seconds, unless the PDP's "
        "PDP_LOCAL_FACTS_WAIT_TIMEOUT sets another. The "
        "PDP waits on the writes of users.create(), users.update(), users.sync(), "
        "users.assign_role(), users.unassign_role(), tenants.create(), "
        "role_assignments.assign(), role_assignments.unassign(), resource_instances.create(), "
        "resource_instances.update() and relationship_tuples.create() only. A PDP older than "
        "0.9.1 does not wait on users.unassign_role() or role_assignments.unassign(). The PDP "
        "forwards every other facts request without waiting, such as users.delete(), "
        "tenants.update() and the bulk methods.",
    )
    facts_sync_timeout_policy: Literal["ignore", "fail"] | None = Field(
        default=None,
        description="The policy to apply when the facts sync timeout is reached.",
    )
    ssl_context: ssl.SSLContext | None = Field(
        default=None,
        description="The TLS settings, trusted certificates included, of every HTTPS "
        "connection the client opens: to the Permit REST API, Elements, the PDP's decision "
        "routes and its API, and the facts requests sent through the PDP. One context "
        "verifies them all. For example, ssl.create_default_context(cafile=certifi.where()) "
        "trusts certifi's CA bundle in place of Python's default store, and the context's "
        "load_verify_locations(cafile='/path/to/private-ca.pem') adds a private CA to it. It "
        "must be a client context that verifies the server's certificate and hostname: a "
        "context made for servers (ssl.PROTOCOL_TLS_SERVER), or one whose verify_mode is "
        "ssl.CERT_NONE or whose check_hostname is False, is rejected when the configuration "
        "is created and when a client, or an API object or enforcer on its own, is built from "
        "it. The client uses the context as given, without copying it, and does not check it "
        "again after it is built. A configuration that holds a context cannot be pickled or "
        "deep-copied, because an ssl.SSLContext cannot. None, the default, uses aiohttp's "
        "default context, which trusts Python's default certificate store. A URL that starts "
        "with http://, such as the default pdp, opens no TLS connection.",
    )

    class Config:
        arbitrary_types_allowed = True

    def __repr_args__(self) -> Sequence[tuple[str | None, Any]]:
        """The fields ``repr()`` and ``str()`` show, with ``pdp`` and ``api_url`` hidden as needed.

        A ``pdp`` or ``api_url`` that every request refuses, one that may hold a user name or
        password, is shown as ``<url with credentials hidden>``, and any other as it is. The
        attributes hold the values as given.
        """
        return [
            (name, shown_url(value) if name in _URL_FIELDS and isinstance(value, str) else value)
            for name, value in super().__repr_args__()
        ]

    @validator("ssl_context", pre=True)
    @classmethod
    def _require_a_verifying_client_context(cls, context: object) -> object:
        """Reject an ``ssl_context`` the SDK cannot connect with, or that verifies nothing.

        Raises:
            TypeError: If it is neither None nor an ``ssl.SSLContext``.
            ValueError: If it is a server context, or does not verify the server's
                certificate or hostname.
        """
        require_verifying_client_context(context)
        return context
