"""Explicit domain predicates for C-01, C-02, C-03, C-06 and C-09.

The inputs are authoritative, canonicalized evidence from organizations,
service profiles, geofences, resource state and compliance sources. This
module does not invent agreements, geospatial coverage or certifications.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

from .reference import InputDataError


@dataclass(frozen=True)
class OrganizationEvidence:
    fleet_active: bool
    integration_agreement_active: bool
    source_organization_authorized: bool


@dataclass(frozen=True)
class ServiceEvidence:
    required_service_profile: str
    fleet_supported_profiles: frozenset[str]
    vehicle_supported_profiles: frozenset[str]
    required_handling: frozenset[str]
    available_handling: frozenset[str]
    contractual_restrictions_accepted: bool


@dataclass(frozen=True)
class GeographyEvidence:
    pickup_in_admitted_zone: bool
    delivery_in_admitted_zone: bool
    authorized_cross_zone_rule_applies: bool


@dataclass(frozen=True)
class OperationalEvidence:
    vehicle_status: str
    agent_required: bool
    agent_status: str | None
    blocked_by_incident: bool
    in_maintenance: bool
    resource_suspended: bool


@dataclass(frozen=True)
class ComplianceEvidence:
    agent_qualifications_required: frozenset[str]
    agent_qualifications_verified: frozenset[str]
    vehicle_approvals_required: frozenset[str]
    vehicle_approvals_verified: frozenset[str]
    other_legal_and_contractual_conditions_met: bool


@dataclass(frozen=True)
class ExternalEvidence:
    organization: OrganizationEvidence
    service: ServiceEvidence
    geography: GeographyEvidence
    operation: OperationalEvidence
    compliance: ComplianceEvidence


def _boolean(value: object, field: str) -> bool:
    if type(value) is not bool:
        raise InputDataError(f"{field} must be explicit Boolean evidence")
    return value


def _symbols(items: object, field: str) -> frozenset[str]:
    if type(items) is not frozenset or any(not isinstance(x, str) or not x.strip() for x in items):
        raise InputDataError(f"{field} must be an explicit frozenset of nonempty identifiers")
    return items


def evaluate_external(evidence: ExternalEvidence) -> Mapping[str, bool]:
    """Compute the five externally grounded eligibility predicates."""
    if not isinstance(evidence, ExternalEvidence):
        raise InputDataError("complete ExternalEvidence is required")
    org, service, geo, op, comp = (
        evidence.organization, evidence.service, evidence.geography,
        evidence.operation, evidence.compliance,
    )
    if not isinstance(service.required_service_profile, str) or not service.required_service_profile.strip():
        raise InputDataError("required_service_profile is missing")
    if not isinstance(op.vehicle_status, str) or not op.vehicle_status.strip():
        raise InputDataError("vehicle canonical status is missing")
    if op.vehicle_status not in {"available", "in_route", "maintenance", "unavailable"}:
        raise InputDataError("vehicle canonical status is unclassified")
    if op.agent_status is not None and op.agent_status not in {"available", "in_route", "unavailable"}:
        raise InputDataError("agent canonical status is unclassified")
    for field, value in {
        "fleet_active": org.fleet_active,
        "integration_agreement_active": org.integration_agreement_active,
        "source_organization_authorized": org.source_organization_authorized,
        "contractual_restrictions_accepted": service.contractual_restrictions_accepted,
        "pickup_in_admitted_zone": geo.pickup_in_admitted_zone,
        "delivery_in_admitted_zone": geo.delivery_in_admitted_zone,
        "authorized_cross_zone_rule_applies": geo.authorized_cross_zone_rule_applies,
        "agent_required": op.agent_required,
        "blocked_by_incident": op.blocked_by_incident,
        "in_maintenance": op.in_maintenance,
        "resource_suspended": op.resource_suspended,
        "other_legal_and_contractual_conditions_met": comp.other_legal_and_contractual_conditions_met,
    }.items():
        _boolean(value, field)
    for field, value in {
        "fleet_supported_profiles": service.fleet_supported_profiles,
        "vehicle_supported_profiles": service.vehicle_supported_profiles,
        "required_handling": service.required_handling,
        "available_handling": service.available_handling,
        "agent_qualifications_required": comp.agent_qualifications_required,
        "agent_qualifications_verified": comp.agent_qualifications_verified,
        "vehicle_approvals_required": comp.vehicle_approvals_required,
        "vehicle_approvals_verified": comp.vehicle_approvals_verified,
    }.items():
        _symbols(value, field)
    result = {
        "C-01": (org.fleet_active and org.integration_agreement_active and
                 org.source_organization_authorized),
        "C-02": (service.required_service_profile in service.fleet_supported_profiles and
                 service.required_service_profile in service.vehicle_supported_profiles and
                 service.required_handling.issubset(service.available_handling) and
                 service.contractual_restrictions_accepted),
        "C-03": ((geo.pickup_in_admitted_zone and geo.delivery_in_admitted_zone) or
                 geo.authorized_cross_zone_rule_applies),
        "C-06": (op.vehicle_status == "available" and
                 (not op.agent_required or op.agent_status == "available") and
                 not op.blocked_by_incident and not op.in_maintenance and
                 not op.resource_suspended),
        "C-09": (comp.agent_qualifications_required.issubset(comp.agent_qualifications_verified) and
                 comp.vehicle_approvals_required.issubset(comp.vehicle_approvals_verified) and
                 comp.other_legal_and_contractual_conditions_met),
    }
    return MappingProxyType(result)
