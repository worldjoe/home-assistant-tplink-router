"""Assign unprofiled clients to the BE900 HomeShield Unknown profile."""

from __future__ import annotations

import json
from urllib.parse import urlencode

from macaddress import EUI48
from tplinkrouterc6u import AbstractRouter, TplinkRouterSG
from tplinkrouterc6u.client.c6u import TplinkRequest, TplinkRouter, TplinkRouterJson

from .utils import validate_mac_address

_PATH = "admin/avira_parental_control?form=avira_pactrl"


def supports_unknown_profile(router: AbstractRouter, model: str | None) -> bool:
    """Limit automatic writes to the router and LuCI transports verified here."""
    return isinstance(model, str) and model.strip().casefold() == "archer be900" and isinstance(
        router, (TplinkRouter, TplinkRouterSG)
    )


def _request(router: AbstractRouter, params: dict):
    data = urlencode(params)
    if isinstance(router, TplinkRouterJson):
        # This form uses encrypted form data, not the JSON/query conversion
        # normally performed by TplinkRouterJson.request().
        headers = router._headers_request
        original = headers.get("Content-Type")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            return TplinkRequest.request(router, _PATH, data)
        finally:
            if original is None:
                del headers["Content-Type"]
            else:
                headers["Content-Type"] = original
    return router.request(_PATH, data)


def _list(value, name: str) -> list:
    # This firmware represents empty lists as an empty object.
    if value == {}:
        return []
    if not isinstance(value, list):
        raise ValueError(f"Unexpected {name} in parental controls response")
    return value


def _mac(value: str) -> str:
    try:
        return str(EUI48(value))
    except (TypeError, ValueError) as err:
        raise ValueError("Invalid MAC address in parental controls response") from err


def _profile(data: dict) -> tuple[dict, list[dict]]:
    profiles = _list(data["ownerList"], "owner list")
    matches = [profile for profile in profiles if profile["name"] == "Unknown"]
    if len(matches) != 1:
        raise ValueError("Expected exactly one parental controls profile named Unknown")
    return matches[0], profiles


def _profile_macs(profile: dict) -> list[str]:
    return [_mac(device["mac"]) for device in _list(profile["clientList"], "client list")]


def parse_excluded_macs(value: str) -> set[str]:
    """Validate and normalize a comma-separated list of MAC addresses."""
    if not value.strip():
        return set()
    result = set()
    for item in value.split(","):
        address = validate_mac_address(item)
        digits = address.replace("-", "").replace(":", "").replace(".", "")
        result.add("-".join(digits[i:i + 2] for i in range(0, 12, 2)).upper())
    return result


def reconcile_unknown_devices(
    router: AbstractRouter, excluded_macs: set[str] | None = None
) -> int:
    """Assign online, unprofiled clients without moving clients from other profiles."""
    owners = _request(router, {"operation": "getOwnerTotalData"})
    target, profiles = _profile(owners)
    assigned = {mac for profile in profiles for mac in _profile_macs(profile)}
    devices = _request(router, {"operation": "getDevicesList"})
    candidates = {
        _mac(device["mac"])
        for device in _list(devices["clientList"], "device list")
        if device["online"] is True and str(device["ownerId"]) == "-1"
    } - assigned - (excluded_macs or set())
    if not candidates:
        return 0

    existing = _profile_macs(target)
    capacity = int(owners["clientPerOwnerMax"])
    available = capacity - len(existing)
    if available <= 0:
        raise ValueError(
            f"Unknown parental controls profile has insufficient capacity "
            f"({len(existing)} existing, {len(candidates)} pending, limit {capacity})"
        )
    remaining = max(0, len(candidates) - available)
    candidates = set(sorted(candidates)[:available])

    free = _request(
        router, {"operation": "getFreeWebsite", "ownerId": target["ownerId"]}
    )
    categories = _list(target["filterCategoriesList"], "filter categories")
    websites = _list(target["filterWebsiteList"], "filtered websites")
    free_websites = _list(free["filterFreeWebsiteList"], "allowed websites")
    bedtime = target["bedtime"]
    if bedtime["mode"] != "everyday":
        raise ValueError("Unknown profile uses an unsupported bedtime mode")
    everyday = bedtime["everyday"]
    bedtime_payload = {
        "enable": bedtime["enable"],
        "everyday": {
            "bedtimeBegin": str(everyday["bedtimeBegin"]),
            "bedtimeEnd": str(everyday["bedtimeEnd"]),
        },
    }

    latest, latest_profiles = _profile(
        _request(router, {"operation": "getOwnerTotalData"})
    )
    if latest != target or any(
        candidates.intersection(_profile_macs(profile)) for profile in latest_profiles
    ):
        raise RuntimeError("Parental controls profiles changed during update; retrying next poll")

    _request(router, {
        "operation": "addOwnerInList",
        "ownerId": target["ownerId"],
        "name": target["name"],
        "age": target["age"],
        "internetBlocked": str(target["internetBlocked"]).lower(),
        "allDeviceMac": json.dumps(existing + sorted(candidates)),
        "filterCategoriesList": json.dumps(categories),
        "filterWebsiteList": json.dumps(websites),
        "bedtime": json.dumps(bedtime_payload),
        "filterFreeWebsiteList": json.dumps(free_websites),
    })
    updated, _ = _profile(_request(router, {"operation": "getOwnerTotalData"}))
    if not set(existing).union(candidates).issubset(set(_profile_macs(updated))):
        raise RuntimeError("Router did not retain all devices in Unknown profile")
    updated_free = _request(
        router, {"operation": "getFreeWebsite", "ownerId": target["ownerId"]}
    )
    if (
        any(updated[key] != target[key] for key in ("ownerId", "name", "age", "internetBlocked", "bedtime"))
        or _list(updated["filterCategoriesList"], "filter categories") != categories
        or _list(updated["filterWebsiteList"], "filtered websites") != websites
        or _list(updated_free["filterFreeWebsiteList"], "allowed websites") != free_websites
    ):
        raise RuntimeError("Router changed Unknown profile settings during assignment")
    if remaining:
        raise ValueError(
            f"Unknown parental controls profile is full; {remaining} online devices remain unassigned"
        )
    return len(candidates)
