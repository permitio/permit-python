from permit.api.access_requests import AccessRequestsApi
from permit.api.condition_set_rules import ConditionSetRulesApi
from permit.api.condition_sets import ConditionSetsApi
from permit.api.deprecated import DeprecatedApi
from permit.api.environments import EnvironmentsApi
from permit.api.groups import GroupsApi
from permit.api.pdps import PdpsApi
from permit.api.projects import ProjectsApi
from permit.api.relationship_tuples import RelationshipTuplesApi
from permit.api.resource_action_groups import ResourceActionGroupsApi
from permit.api.resource_actions import ResourceActionsApi
from permit.api.resource_attributes import ResourceAttributesApi
from permit.api.resource_instances import ResourceInstancesApi
from permit.api.resource_relations import ResourceRelationsApi
from permit.api.resource_roles import ResourceRolesApi
from permit.api.resources import ResourcesApi
from permit.api.role_assignments import RoleAssignmentsApi
from permit.api.roles import RolesApi
from permit.api.tenants import TenantsApi
from permit.api.user_attributes import UserAttributesApi
from permit.api.user_invites import UserInvitesApi
from permit.api.users import UsersApi
from permit.config import PermitConfig


class PermitApiClient(DeprecatedApi):
    """Entry point to the Permit REST API; one attribute per API area.

    Every request of these APIs raises ``ValueError``, and is not sent, when ``api_url``
    holds an ``@``, as a URL with a user name or password does, or does not parse as a URL.
    So do the facts requests sent to ``pdp`` with ``proxy_facts_via_pdp`` on, for such a
    ``pdp``.
    """

    def __init__(self, config: PermitConfig) -> None:
        """Constructs a new instance of the ApiClient class with the specified SDK configuration.

        Args:
            config: The configuration for the Permit SDK.
        """
        super().__init__(config)

        self._access_requests = AccessRequestsApi(config)
        self._condition_set_rules = ConditionSetRulesApi(config)
        self._condition_sets = ConditionSetsApi(config)
        self._environments = EnvironmentsApi(config)
        self._groups = GroupsApi(config)
        self._pdps = PdpsApi(config)
        self._projects = ProjectsApi(config)
        self._action_groups = ResourceActionGroupsApi(config)
        self._resource_actions = ResourceActionsApi(config)
        self._resource_attributes = ResourceAttributesApi(config)
        self._resource_roles = ResourceRolesApi(config)
        self._resource_relations = ResourceRelationsApi(config)
        self._resource_instances = ResourceInstancesApi(config)
        self._resources = ResourcesApi(config)
        self._role_assignments = RoleAssignmentsApi(config)
        self._relationship_tuples = RelationshipTuplesApi(config)
        self._roles = RolesApi(config)
        self._tenants = TenantsApi(config)
        self._user_attributes = UserAttributesApi(config)
        self._user_invites = UserInvitesApi(config)
        self._users = UsersApi(config)

    @property
    def access_requests(self) -> AccessRequestsApi:
        """API for filing and reviewing access requests. Early access: the API may change.

        See: https://api.permit.io/v2/redoc#tag/Access-Requests-(EAP)
        """
        return self._access_requests

    @property
    def condition_set_rules(self) -> ConditionSetRulesApi:
        """API for managing condition set rules.

        See: https://api.permit.io/v2/redoc#tag/Condition-Set-Rules
        """
        return self._condition_set_rules

    @property
    def condition_sets(self) -> ConditionSetsApi:
        """API for managing condition sets.

        See: https://api.permit.io/v2/redoc#tag/Condition-Sets
        """
        return self._condition_sets

    @property
    def projects(self) -> ProjectsApi:
        """API for managing projects.

        See: https://api.permit.io/v2/redoc#tag/Projects
        """
        return self._projects

    @property
    def environments(self) -> EnvironmentsApi:
        """API for managing environments.

        See: https://api.permit.io/v2/redoc#tag/Environments
        """
        return self._environments

    @property
    def groups(self) -> GroupsApi:
        """API for managing groups.

        See: https://api.permit.io/v2/redoc#tag/Groups
        """
        return self._groups

    @property
    def pdps(self) -> PdpsApi:
        """API for acting on the environment's PDPs, such as refreshing their data.

        See: https://api.permit.io/v2/redoc#tag/Policy-Decision-Points
        """
        return self._pdps

    @property
    def action_groups(self) -> ResourceActionGroupsApi:
        """API for managing resource action groups.

        See: https://api.permit.io/v2/redoc#tag/Resource-Action-Groups
        """
        return self._action_groups

    @property
    def resource_actions(self) -> ResourceActionsApi:
        """API for managing resource actions.

        See: https://api.permit.io/v2/redoc#tag/Resource-Actions
        """
        return self._resource_actions

    @property
    def resource_attributes(self) -> ResourceAttributesApi:
        """API for managing resource attributes.

        See: https://api.permit.io/v2/redoc#tag/Resource-Attributes
        """
        return self._resource_attributes

    @property
    def resource_roles(self) -> ResourceRolesApi:
        """API for managing resource roles.

        See: https://api.permit.io/v2/redoc#tag/Resource-Roles
        """
        return self._resource_roles

    @property
    def resource_relations(self) -> ResourceRelationsApi:
        """API for managing resource relations.

        See: https://api.permit.io/v2/redoc#tag/Resource-Relations
        """
        return self._resource_relations

    @property
    def resource_instances(self) -> ResourceInstancesApi:
        """API for managing resource instances.

        See: https://api.permit.io/v2/redoc#tag/Resource-Instances
        """
        return self._resource_instances

    @property
    def resources(self) -> ResourcesApi:
        """API for managing resources.

        See: https://api.permit.io/v2/redoc#tag/Resources
        """
        return self._resources

    @property
    def role_assignments(self) -> RoleAssignmentsApi:
        """API for managing role assignments.

        See: https://api.permit.io/v2/redoc#tag/Role-Assignments
        """
        return self._role_assignments

    @property
    def relationship_tuples(self) -> RelationshipTuplesApi:
        """API for managing relationship tuples.

        See: https://api.permit.io/v2/redoc#tag/Relationship-tuples
        """
        return self._relationship_tuples

    @property
    def roles(self) -> RolesApi:
        """API for managing roles.

        See: https://api.permit.io/v2/redoc#tag/Roles
        """
        return self._roles

    @property
    def tenants(self) -> TenantsApi:
        """API for managing tenants.

        See: https://api.permit.io/v2/redoc#tag/Tenants
        """
        return self._tenants

    @property
    def user_attributes(self) -> UserAttributesApi:
        """API for managing the attributes defined on users.

        See: https://api.permit.io/v2/redoc#tag/User-Attributes
        """
        return self._user_attributes

    @property
    def user_invites(self) -> UserInvitesApi:
        """API for managing user invites.

        See: https://api.permit.io/v2/redoc#tag/User-Invites
        """
        return self._user_invites

    @property
    def users(self) -> UsersApi:
        """API for managing users.

        See: https://api.permit.io/v2/redoc#tag/Users
        """
        return self._users
