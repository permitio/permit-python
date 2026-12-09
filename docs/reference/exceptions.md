# Exceptions

The SDK's exceptions are `PermitError` subclasses. A call to the Permit REST API that the API
answers with an error status raises a `PermitApiError` or one of its subclasses, and so does a
2xx answer labelled JSON whose body is not JSON the SDK can decode. A request to the API or the
PDP that cannot reach it, or that takes longer than `api_timeout` or `pdp_timeout`, raises a
`PermitConnectionError`, and so does an authorization query that the PDP answers with an error
status or with a body the SDK cannot read. A 2xx answer from the API that is not labelled JSON,
such as a proxy's `text/html` page, raises a `PermitConnectionError` too, as it did before 3.1.0.

A `pdp` or `api_url` that holds an `@`, as a URL with a user name or password does, or that
does not parse as a URL, makes every request to it raise a `ValueError`, not a `PermitError`,
before anything is sent. Before 3.1.0, aiohttp raised a `ValueError` of its own for a
well-formed `http` or `https` URL with a user name or password; some of the other forms raised
`PermitConnectionError`, and now raise this `ValueError` too.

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
