"""Tell the hosted cloud PDP from a container PDP, for the routes only a container PDP serves.

The cloud PDP serves the decision routes (``/allowed``, ``/allowed/bulk``,
``/authorized_users``, ``/user-permissions``, ``/user-tenants`` and AuthZEN) and ``/health``.
A container PDP serves those too, and also the routes the cloud PDP does not:
``/allowed_url``, ``/allowed/all-tenants``, the ``/local`` routes of ``permit.pdp_api``, and
the ``/facts`` routes that ``proxy_facts_via_pdp`` sends the facts methods of ``permit.api``
to.

The cloud PDP answers a route it does not serve with a 404 that has an empty body. A
container PDP's own 404 has a JSON body, and so does the API's 404 that its ``/facts``
routes pass on, such as for a tenant that does not exist.
"""

from http import HTTPStatus

import aiohttp
from yarl import URL

from permit.utils.sdk_logger import shown_url, without_userinfo

CLOUD_PDP_HOST = "cloudpdp.api.permit.io"
"""The host of the hosted cloud PDP."""

SETUP_PDP_DOCS_LINK = "https://docs.permit.io/sdk/python/quickstart-python/#2-setup-your-pdp-policy-decision-point-container"

USE_A_CONTAINER_PDP = "Point the SDK's `pdp` setting at a container PDP to use it."
USE_A_CONTAINER_PDP_FOR_FACTS = (
    "Point the SDK's `pdp` setting at a container PDP to use it, or turn proxy_facts_via_pdp "
    "off to send facts to the Permit REST API."
)
USE_A_CONTAINER_PDP_FOR_ALL_TENANTS = (
    "Point the SDK's `pdp` setting at a container PDP to use it. On a hosted PDP, such as the "
    "cloud PDP, call permit.get_user_permissions() with no `tenants` filter instead: it lists "
    "the user's permissions in every tenant."
)


def is_cloud_pdp(pdp_url: str) -> bool:
    """Whether ``pdp_url`` is the address of the hosted cloud PDP.

    Args:
        pdp_url: A PDP address, as the SDK's ``pdp`` setting takes it.

    Returns:
        True if the URL's host is the cloud PDP's, whatever its scheme, port or path.
    """
    try:
        host = URL(pdp_url).host
    except ValueError:
        return False
    return host == CLOUD_PDP_HOST


async def is_cloud_pdp_route_not_found(response: aiohttp.ClientResponse, pdp_url: str) -> bool:
    """Whether a PDP's ``response`` is the cloud PDP's 404 for a route it does not serve.

    It is when the status is 404 and either ``pdp_url`` is the cloud PDP's address or the
    body is empty, with no bytes at all, which is how the cloud PDP answers such a route. A
    404 with a body, even one of only whitespace, comes from a container PDP, or from the
    API through a container PDP's ``/facts`` routes, and is a real "not found".

    Any 404 from the cloud PDP's address counts, whatever its body, because the cloud PDP
    serves none of these routes. If it starts to serve one, its real "not found" for that
    route has to be told apart here.

    Args:
        response: The PDP's response to a request for a route only the container PDP serves.
        pdp_url: The address of the PDP the request was sent to, as the SDK's ``pdp``
            setting gives it.

    Returns:
        True if the response is the cloud PDP's 404 for a route it does not serve.
    """
    if response.status != HTTPStatus.NOT_FOUND:
        return False
    if is_cloud_pdp(pdp_url):
        return True
    return not await response.read()


def container_pdp_only_message(
    caller: str, route: str, pdp_url: str, advice: str = USE_A_CONTAINER_PDP
) -> str:
    """The error message for a route only the container PDP serves, that a PDP answered 404.

    Away from the cloud PDP's address, the 404 can also come from a proxy or gateway in
    front of a container PDP that drops the route, so the message says to check for one
    before it gives ``advice``.

    Args:
        caller: What sent the request, such as ``permit.check_url()``.
        route: The route the PDP answered 404 for, such as ``/allowed_url``.
        pdp_url: The address of that PDP, as the SDK's ``pdp`` setting gives it. The
            message shows it without a user name or password.
        advice: What to do instead.

    Returns:
        The message, which names the route and says that it needs the container PDP.
    """
    pdp_shown = without_userinfo(pdp_url)
    if is_cloud_pdp(pdp_url):
        found = (
            f"{caller} got status code 404 from the PDP at {pdp_shown}: only the container PDP "
            f"serves {route}, and the cloud PDP does not."
        )
    else:
        found = (
            f"{caller} got status code 404 from the PDP at {pdp_shown} for {route}, which only "
            f"the container PDP serves; the cloud PDP answers 404 for it. If {pdp_shown} is a "
            f"container PDP, check that no proxy or gateway in front of it drops {route}. "
            f"Otherwise:"
        )
    return f"{found}\n{advice}\nRead more about setting up the PDP at {SETUP_PDP_DOCS_LINK}"


def facts_proxied_to_the_cloud_pdp(pdp_url: str) -> str:
    """The warning for a client with ``proxy_facts_via_pdp`` on whose PDP is the cloud PDP.

    Args:
        pdp_url: The cloud PDP's address, as the SDK's ``pdp`` setting gives it. The warning
            shows it as ``shown_url`` does: ``<url with credentials hidden>`` in place of a
            URL that may hold a user name or password.

    Returns:
        The warning's text.
    """
    return (
        f"proxy_facts_via_pdp is on, so the facts methods of permit.api send their requests to "
        f"the PDP's /facts routes, but pdp is the cloud PDP ({shown_url(pdp_url)}), "
        f"which does not serve them: each of those requests will fail with status code 404.\n"
        f"{USE_A_CONTAINER_PDP_FOR_FACTS}\n"
        f"Read more about setting up the PDP at {SETUP_PDP_DOCS_LINK}"
    )
