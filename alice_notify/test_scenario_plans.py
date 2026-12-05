"""Offline checks for the approval gate; no requests to Yandex."""
import tempfile
import unittest
from copy import deepcopy
from fastapi import HTTPException
from scenario_plans import ScenarioPlans, subset

SPEC = {"name":"Example","icon":"home","triggers":[{"trigger":{"type":"scenario.trigger.voice","value":"Test phrase"}}],"steps":[{"type":"example","parameters":{}}]}

class FakeClient:
    def __init__(self):
        self.items = {}
        self.writes = 0

    async def scenarios(self):
        return list(self.items.values())

    async def scenario_edit_info(self, sid):
        return deepcopy(self.items[sid])

    async def create_scenario(self, spec):
        self.writes += 1
        self.items["newid"] = {**deepcopy(spec), "id":"newid"}
        return "newid"

    async def update_scenario(self, sid, spec):
        self.writes += 1
        self.items[sid] = {**deepcopy(spec), "id":sid}

    async def delete_scenario(self, sid):
        self.writes += 1
        del self.items[sid]


class Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.client = FakeClient()
        self.plans = ScenarioPlans(lambda: self.client, self.tmp.name)

    async def test_creation_requires_approval_and_single_use(self):
        p = await self.plans.prepare({"operation":"create","spec":SPEC})
        self.assertEqual(self.client.writes, 0)
        self.assertEqual(p["state"], "pending")
        r = await self.plans.resolve(p["plan_id"], True)
        self.assertEqual(r["state"], "verified")
        self.assertEqual(self.client.writes, 1)
        with self.assertRaises(HTTPException):
            await self.plans.resolve(p["plan_id"], True)
        self.assertEqual(self.client.writes, 1)

    async def test_cancel(self):
        p = await self.plans.prepare({"operation":"create","spec":SPEC})
        self.assertEqual((await self.plans.resolve(p["plan_id"], False))["state"], "cancelled")
        self.assertEqual(self.client.writes, 0)

    async def test_update_stale(self):
        self.client.items["oldid"] = {**deepcopy(SPEC),"id":"oldid","is_active":True}
        p = await self.plans.prepare({"operation":"update","scenario_id":"oldid","spec":{**SPEC,"name":"Renamed","is_active":True}})
        self.client.items["oldid"]["name"] = "Changed in app"
        with self.assertRaises(HTTPException):
            await self.plans.resolve(p["plan_id"], True)
        self.assertEqual(self.client.writes, 0)
        self.assertEqual(self.plans.public()["state"], "stale")

    async def test_metadata_preserved_explicitly(self):
        self.client.items["oldid"] = {**deepcopy(SPEC),"id":"oldid","is_active":True}
        with self.assertRaises(HTTPException):
            await self.plans.prepare({"operation":"update","scenario_id":"oldid","spec":SPEC})
        self.assertEqual(self.client.writes, 0)

    async def test_service_scenario_blocked(self):
        self.client.items["oldid"] = {**deepcopy(SPEC),"id":"oldid","name":"ХА test"}
        with self.assertRaises(HTTPException):
            await self.plans.prepare({"operation":"delete","scenario_id":"oldid"})
        self.assertEqual(self.client.writes, 0)

    async def test_delete_approved(self):
        self.client.items["oldid"] = {**deepcopy(SPEC),"id":"oldid"}
        p = await self.plans.prepare({"operation":"delete","scenario_id":"oldid"})
        self.assertEqual(self.client.writes, 0)
        r = await self.plans.resolve(p["plan_id"], True)
        self.assertEqual(r["state"], "verified")
        self.assertEqual(self.client.writes, 1)

    async def test_expired(self):
        p = await self.plans.prepare({"operation":"create","spec":SPEC})
        self.plans.plan["expires"] = 0
        with self.assertRaises(HTTPException):
            await self.plans.resolve(p["plan_id"], True)
        self.assertEqual(self.client.writes, 0)

    async def test_subset(self):
        self.assertTrue(subset({"x":[{"v":1}]},{"x":[{"v":1,"more":2}]}))
        self.assertFalse(subset({"x":[{"v":1}]},{"x":[{"v":2}]}))
        self.assertFalse(subset({"x":True},{"x":1}))


if __name__ == "__main__":
    unittest.main()
