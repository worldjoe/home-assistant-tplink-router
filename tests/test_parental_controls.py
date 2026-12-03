import copy
import json
from urllib.parse import parse_qs
from unittest.mock import Mock, patch

import pytest
from tplinkrouterc6u import TplinkRouterSG
from tplinkrouterc6u.client.c6u import TplinkRouter

from custom_components.tplink_router.parental_controls import (
    parse_excluded_macs,
    reconcile_unknown_devices,
    supports_unknown_profile,
)

EXISTING = "AA-BB-CC-DD-EE-01"
NEW = "AA-BB-CC-DD-EE-02"
OTHER = "AA-BB-CC-DD-EE-03"
OFFLINE = "AA-BB-CC-DD-EE-04"


class ParentalRouter:
    def __init__(self):
        self.owners = {
            "clientPerOwnerMax": 32,
            "ownerList": [
                {
                    "ownerId": "2",
                    "name": "Unknown",
                    "age": 0,
                    "internetBlocked": False,
                    "clientList": [{"mac": EXISTING}],
                    "filterCategoriesList": {},
                    "filterWebsiteList": [{"url": "example.invalid"}],
                    "bedtime": {
                        "mode": "everyday",
                        "enable": True,
                        "everyday": {"bedtimeBegin": 1380, "bedtimeEnd": 360},
                    },
                },
                {"ownerId": "1", "name": "Adults", "clientList": [{"mac": OTHER}]},
            ],
        }
        self.devices = [
            {"mac": NEW.replace("-", ":"), "ownerId": -1, "online": True},
            {"mac": OTHER, "ownerId": -1, "online": True},
            {"mac": EXISTING, "ownerId": 2, "online": True},
            {"mac": OFFLINE, "ownerId": -1, "online": False},
        ]
        self.writes = []
        self.owner_reads = 0
        self.change_during_update = False
        self.store_write = True

    def request(self, path, body):
        params = {key: values[0] for key, values in parse_qs(body).items()}
        assert path == "admin/avira_parental_control?form=avira_pactrl"
        operation = params["operation"]
        if operation == "getOwnerTotalData":
            self.owner_reads += 1
            result = copy.deepcopy(self.owners)
            if self.change_during_update and self.owner_reads == 2:
                result["ownerList"][0]["age"] = 1
            return result
        if operation == "getDevicesList":
            return {"clientList": copy.deepcopy(self.devices)}
        if operation == "getFreeWebsite":
            return {"filterFreeWebsiteList": [{"url": "allowed.invalid"}]}
        if operation == "addOwnerInList":
            self.writes.append(params)
            if self.store_write:
                macs = json.loads(params["allDeviceMac"])
                self.owners["ownerList"][0]["clientList"] = [{"mac": mac} for mac in macs]
                for device in self.devices:
                    if device["mac"].replace(":", "-") in macs:
                        device["ownerId"] = 2
            return {}
        raise AssertionError(operation)


def test_assigns_only_online_unprofiled_devices_and_preserves_settings():
    router = ParentalRouter()
    assert reconcile_unknown_devices(router) == 1
    written = router.writes[0]
    assert json.loads(written["allDeviceMac"]) == [EXISTING, NEW]
    assert written["ownerId"] == "2"
    assert written["internetBlocked"] == "false"
    assert json.loads(written["filterCategoriesList"]) == []
    assert json.loads(written["filterWebsiteList"]) == [{"url": "example.invalid"}]
    assert json.loads(written["filterFreeWebsiteList"]) == [{"url": "allowed.invalid"}]
    assert json.loads(written["bedtime"]) == {
        "enable": True,
        "everyday": {"bedtimeBegin": "1380", "bedtimeEnd": "360"},
    }
    assert reconcile_unknown_devices(router) == 0
    assert len(router.writes) == 1


def test_exclusions_ignore_address_format_and_preserve_existing_memberships():
    router = ParentalRouter()
    router.devices.append({"mac": "AA:BB:CC:DD:EE:05", "ownerId": -1, "online": True})
    excluded = parse_excluded_macs("aa:bb:cc:dd:ee:02, aabb.ccdd.ee01, aabbccddee03")
    assert reconcile_unknown_devices(router, excluded) == 1
    assert json.loads(router.writes[0]["allDeviceMac"]) == [EXISTING, "AA-BB-CC-DD-EE-05"]
    assert router.owners["ownerList"][1]["clientList"] == [{"mac": OTHER}]
    assert reconcile_unknown_devices(router, excluded) == 0


def test_excluding_all_candidates_skips_write_even_when_profile_full():
    router = ParentalRouter()
    router.owners["clientPerOwnerMax"] = 1
    assert reconcile_unknown_devices(router, parse_excluded_macs("aabbccddee02")) == 0
    assert not router.writes


def test_full_profile_and_concurrent_changes_never_write():
    router = ParentalRouter()
    router.owners["clientPerOwnerMax"] = 1
    with pytest.raises(ValueError, match="insufficient capacity"):
        reconcile_unknown_devices(router)
    assert not router.writes

    router.owners["clientPerOwnerMax"] = 32
    router.change_during_update = True
    with pytest.raises(RuntimeError, match="changed during update"):
        reconcile_unknown_devices(router)
    assert not router.writes


def test_assigns_available_slots_and_reports_remaining_devices():
    router = ParentalRouter()
    router.owners["clientPerOwnerMax"] = 2
    router.devices.append({"mac": "AA-BB-CC-DD-EE-05", "ownerId": -1, "online": True})
    with pytest.raises(ValueError, match="1 online devices remain unassigned"):
        reconcile_unknown_devices(router)
    assert json.loads(router.writes[0]["allDeviceMac"]) == [EXISTING, NEW]


def test_missing_profile_and_unsupported_bedtime_never_write():
    router = ParentalRouter()
    router.owners["ownerList"][0]["name"] = "Different"
    with pytest.raises(ValueError, match="exactly one"):
        reconcile_unknown_devices(router)
    router.owners["ownerList"][0]["name"] = "Unknown"
    router.owners["ownerList"][0]["bedtime"]["mode"] = "customize"
    with pytest.raises(ValueError, match="unsupported bedtime"):
        reconcile_unknown_devices(router)
    assert not router.writes


def test_failed_router_write_is_reported():
    router = ParentalRouter()
    router.store_write = False
    with pytest.raises(RuntimeError, match="did not retain"):
        reconcile_unknown_devices(router)


def test_only_be900_with_known_transport_is_enabled():
    sg = TplinkRouterSG.__new__(TplinkRouterSG)
    classic = TplinkRouter.__new__(TplinkRouter)
    assert supports_unknown_profile(sg, "Archer BE900")
    assert supports_unknown_profile(classic, "Archer BE900")
    assert not supports_unknown_profile(sg, "Archer BE805")
    assert not supports_unknown_profile(sg, None)
    assert not supports_unknown_profile(Mock(), "Archer BE900")


def test_classic_transport_uses_form_data_and_restores_headers():
    from custom_components.tplink_router.parental_controls import _request

    router = TplinkRouter.__new__(TplinkRouter)
    router._headers_request = {"Content-Type": "application/json"}
    with patch("custom_components.tplink_router.parental_controls.TplinkRequest.request") as request:
        request.side_effect = RuntimeError("failed")
        with pytest.raises(RuntimeError):
            _request(router, {"operation": "getDevicesList"})
    assert router._headers_request["Content-Type"] == "application/json"
    assert request.call_args.args[2] == "operation=getDevicesList"


def test_sg_transport_encrypts_form_payload():
    from custom_components.tplink_router.parental_controls import _request

    router = TplinkRouterSG("http://router.invalid", "password")
    router._logged = True
    router._stok = "test"
    router._sysauth = "test"
    router._aes_key = "0123456789012345"
    router._aes_iv = "1234567890123456"
    router._seq = 42
    response = Mock()
    response.json.return_value = {
        "data": router._aes_encrypt(json.dumps({"success": True, "data": {}}))
    }
    with patch("tplinkrouterc6u.client.sg.post", return_value=response) as post:
        assert _request(router, {"operation": "addOwnerInList", "name": "Unknown"}) == {}
    form = parse_qs(post.call_args.kwargs["data"])
    plaintext = parse_qs(router._aes_decrypt(form["data"][0]))
    assert plaintext == {"operation": ["addOwnerInList"], "name": ["Unknown"]}
