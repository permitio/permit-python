# Access requests

`permit.api.access_requests` is an [`AccessRequestsApi`][permit.api.access_requests.AccessRequestsApi] on the async client and a
[`SyncAccessRequestsApi`][permit.api.sync_api_client.SyncAccessRequestsApi] on the blocking client. Early access: the
API may change. The REST API reference documents the endpoints behind it under
[Access Requests (EAP)](https://api.permit.io/v2/redoc#tag/Access-Requests-(EAP)).

It acts as a user named by key, with the API key. To act as the user of an Elements login,
with their Elements token, use the access-request methods of
[`permit.elements`](../elements.md), such as
[`list_access_requests()`][permit.api.elements.ElementsApi.list_access_requests].

::: permit.api.access_requests.AccessRequestsApi

::: permit.api.sync_api_client.SyncAccessRequestsApi

::: permit.api.access_requests.ScopeKey
