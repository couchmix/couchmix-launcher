"""Developer commands always carry this invocation's explicit network grant."""

import argparse
import unittest
from unittest import mock

from test_tool import cmdev


ENDPOINT = {"host": "api.example.com", "port": 443, "proto": "tcp"}


class Grants(unittest.TestCase):
    def agent(self, state="idle"):
        agent = mock.Mock()
        agent.sup.side_effect = lambda cmd, **kw: ({"state": state, "cart": "game.cmx"}
                                                  if cmd == "status" else {"ok": True})
        agent.mark.return_value = 0
        agent.wait.return_value = {"event": "state", "state": "running", "cart": "game.cmx", "t_recv": 0}
        return agent

    def test_parsing_uses_manifest_policy_rules(self):
        self.assertEqual(cmdev.grant_endpoint("API.Example.com.:443/tcp"), ENDPOINT)
        with self.assertRaises(argparse.ArgumentTypeError):
            cmdev.grant_endpoint("localhost:443/tcp")

    def test_launch_explicitly_sends_empty_grant_by_default(self):
        agent = self.agent()
        cmdev.play(agent, "game.cmx")
        self.assertIn(mock.call("launch", cart="game.cmx", network_grant=[], async_prepare=True),
                      agent.sup.call_args_list)

    def test_running_cart_is_stopped_before_new_grant(self):
        agent = self.agent("running")
        cmdev.play(agent, "game.cmx", [ENDPOINT])
        calls = agent.sup.call_args_list
        self.assertLess(calls.index(mock.call("quit")),
                        calls.index(mock.call("launch", cart="game.cmx", network_grant=[ENDPOINT], async_prepare=True)))
        self.assertNotIn(mock.call("restart"), calls)

    def test_push_without_launch_cannot_create_standing_grant(self):
        target = mock.Mock()
        with self.assertRaisesRegex(cmdev.Fail, "requires --launch"):
            cmdev.cmd_push(argparse.Namespace(cart="game.cmx", launch=False, allow_network=[ENDPOINT]), target, None)
        target.ready.assert_not_called()

    def test_run_passes_same_explicit_grant_to_watch(self):
        args = argparse.Namespace(allow_network=[ENDPOINT], watch=True, reset_save=False, verbose=False)
        target, project = mock.Mock(), mock.Mock()
        project.build_cmd = ""
        with mock.patch.object(cmdev, "Agent") as agent, mock.patch.object(cmdev, "cycle", return_value=(True, "sha", False)) as cycle, \
                mock.patch.object(cmdev, "watch") as watch, mock.patch.object(cmdev, "say"):
            cmdev.cmd_run(args, target, project)
        self.assertEqual(cycle.call_args.kwargs["network_grant"], [ENDPOINT])
        self.assertEqual(watch.call_args.kwargs["network_grant"], [ENDPOINT])
        agent.return_value.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
