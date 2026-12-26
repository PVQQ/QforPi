"""Resource limits for Xray and the extra work of finding another node."""
import unittest
from unittest.mock import Mock, patch


class Tuning(unittest.TestCase):
    @patch('os.sched_getaffinity')
    @patch('qforpi.core.memory')
    def test_memory_and_cpus(self, memory, affinity):
        from qforpi import core

        for mib, cpus, width, budget in [
            (432, 4, 4, '144MiB'),    # Zero 2 W
            (950, 4, 4, '316MiB'),    # Pi 4 with 1 GiB
            (1900, 4, 8, None),
            (7900, 4, 8, None),
            (7900, 1, 2, None),       # the service has just one CPU
            (16000, 16, 8, None),
        ]:
            with self.subTest(mib=mib, cpus=cpus):
                memory.return_value = (mib << 20, 0)
                affinity.return_value = set(range(cpus))
                self.assertEqual(core.probe_width(), width)
                self.assertEqual(core.thrift().get('GOMEMLIMIT'), budget)

    @patch('os.sched_getaffinity', side_effect=OSError)
    @patch('qforpi.core.memory', return_value=(0, 0))
    def test_unknown_resources(self, memory, affinity):
        from qforpi import core

        with patch.object(core.os, 'cpu_count', return_value=2) as count:
            self.assertEqual(core.probe_width(), 4)
            count.return_value = None
            self.assertEqual(core.probe_width(), 2)
            self.assertEqual(core.thrift(), {})

    def test_check_uses_same_memory_budget(self):
        from qforpi import core

        with patch.object(core, 'memory', return_value=(432 << 20, 0)), patch.object(core.subprocess, 'run') as run:
            run.return_value.returncode = 0
            self.assertEqual(core.test({}, '/rules'), '')
            env = run.call_args.kwargs['env']
            self.assertEqual(env['GOMEMLIMIT'], '144MiB')
            self.assertEqual(env['XRAY_LOCATION_ASSET'], '/rules')

    def test_smaller_batches_keep_node_order(self):
        from qforpi import core, failover

        nodes = [{'id': str(i)} for i in range(9)]
        svc = Mock()
        state = svc.store.read.return_value
        state.node = svc.live = nodes[0]
        state.all.return_value = nodes
        watch = failover.Failover(svc)
        watch.reachable = Mock(return_value=False)
        watch.probe = Mock(side_effect=[[0, 0, 0, 0], [0, 80, 40, 0]])
        with patch.object(core, 'probe_width', return_value=4):
            watch.look_after(state, svc.have)
        self.assertEqual([call.args[0] for call in watch.probe.call_args_list], [nodes[:4], nodes[4:8]])
        self.assertEqual(watch.standby, {'node': nodes[5], 'for': '0'})
