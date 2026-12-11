# Elements

`permit.elements` logs users into Permit Elements, the embeddable UI components, and acts as
the user of an Elements login on the access requests and operation approvals of an element
(early access: the API may change). It is an `ElementsApi` on the async client and a
`SyncElementsApi` on the blocking client. The REST API reference documents the routes behind
those methods under
[Access Requests (EAP)](https://api.permit.io/v2/redoc#tag/Access-Requests-(EAP)) and
[Operation Approval (EAP)](https://api.permit.io/v2/redoc#tag/Operation-Approval-(EAP)). For
embedding Elements, see the
[Elements overview on docs.permit.io](https://docs.permit.io/embeddable-uis/overview/).

::: permit.api.elements.ElementsApi

::: permit.api.elements.SyncElementsApi

::: permit.api.elements.ElementsToken

::: permit.api.elements.UserLoginAsResponse

::: permit.api.elements.EmbeddedLoginRequestOutput
