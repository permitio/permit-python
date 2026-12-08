# Exceptions

The SDK's exceptions are `PermitError` subclasses. A call to the Permit REST API that the API
answers with an error status raises a `PermitApiError` or one of its subclasses. A request to
the API or the PDP that cannot reach it, or that takes longer than `api_timeout` or
`pdp_timeout`, raises a `PermitConnectionError`, and so does an authorization query that the
PDP answers with an error status or with a body the SDK cannot read.

::: permit.exceptions.PermitError

::: permit.exceptions.PermitApiError

::: permit.exceptions.PermitApiDetailedError

::: permit.exceptions.PermitValidationError

::: permit.exceptions.PermitAlreadyExistsError

::: permit.exceptions.PermitNotFoundError

::: permit.exceptions.PermitConnectionError

::: permit.exceptions.PermitContextError

::: permit.exceptions.PermitContextChangeError

::: permit.exceptions.PermitException
