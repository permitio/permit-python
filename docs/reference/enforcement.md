# Enforcement types

The types that `check()`, `check_url()`, `check_all_tenants()`, `bulk_check()`,
`authorized_users()`, `get_user_permissions()`, `get_user_tenants()` and `filter_objects()`
take and return, on both clients. For how to model and enforce permissions, see
[Check permissions on docs.permit.io](https://docs.permit.io/how-to/enforce-permissions/check/).

::: permit.enforcement.enforcer.User

::: permit.enforcement.enforcer.Resource

::: permit.enforcement.enforcer.Action

::: permit.utils.context.Context

::: permit.enforcement.enforcer.CheckQuery

::: permit.enforcement.interfaces.UserInput
    options:
      inherited_members: true

::: permit.enforcement.interfaces.ResourceInput

::: permit.enforcement.interfaces.AssignedRole

::: permit.enforcement.interfaces.AuthorizedUsersResult

::: permit.enforcement.interfaces.AuthorizedUserAssignment

::: permit.enforcement.interfaces.TenantDetails
