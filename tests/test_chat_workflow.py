"""Delivery boundaries between the Outcomes request queue and the existing wm³ turn."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from outcomes_core import flow, refs
from outcomes_core.chat_workflow import ChatWorkflow, binding
from outcomes_core.hydration import SessionRegistry
from outcomes_core.store import OutcomeError, OutcomeStore
from outcomes_core.tether_client import TetherError

CHAT = '0123456789ab'
SID = '019cbf20-896e-77dd-ace5-e227ec4d99b3'


class Owner:
    """A single owner that rejects sends if phone activity changed its cursor."""
    def __init__(self):
        self.row = dict(id=CHAT, sessionId=SID, n=5, ready=True, state='ended')
        self.sent = []
        self.complete = None

    def worker_request(self, path, data=None):
        if path != '/outcomes/chats/' + CHAT:
            raise AssertionError('unexpected chat or launch: ' + path)
        if data is not None:
            if data['expectedN'] != self.row['n'] or data['sessionId'] != self.row['sessionId']:
                raise TetherError('changed')
            if self.row.get('resumable'):
                if data.get('resume') is not True:
                    raise TetherError('sleeping')
                self.row.pop('resumable')
            elif not self.row['ready'] or 'resume' in data:
                raise TetherError('not resumable')
            self.sent.append(data['text'].split()[2])
            self.row.update(requestId=data['id'], result='running', n=self.row['n'] + 1, ready=False)
        elif self.complete and self.row.get('result') == 'running':
            self.complete(self.sent[-1])
            self.row.update(result='completed', ready=True, n=self.row['n'] + 1)
        return self.row.copy()


class ChatWorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.store = OutcomeStore(root / 'tree', git_commit=False)
        self.registry = SessionRegistry(root / 'sessions.json')
        self.step = self.store.create_outcome('Prepare launch')['outcome']['id']
        self.owner = Owner()
        self.flow = ChatWorkflow(self.store, self.registry, CHAT, self.step, self.owner)
        self.owner.complete = lambda stage: self.store.set_oh_stage(self.step, stage)

    def node(self):
        return self.store.get_node(self.step)

    def start(self):
        self.flow.run('bind')
        with patch.object(self.flow, '_start_monitor') as start:
            self.flow.run('play')
        return start.call_args.args[0]

    def test_reference_does_not_assign_and_a_session_only_serves_one_step(self):
        refs.add(self.store, self.step, ['chat:' + CHAT])
        with self.assertRaisesRegex(OutcomeError, 'not assigned'):
            self.flow.run('next')
        self.flow.run('bind')
        self.assertEqual(self.registry.conversation_step('', SID), (self.step, str(self.store.root)))
        other = self.store.create_outcome('Other project')['outcome']['id']
        ChatWorkflow(self.store, self.registry, CHAT, other, self.owner).run('bind')
        self.assertEqual(binding(self.registry, CHAT), (str(self.store.root), other, SID))
        with self.assertRaisesRegex(OutcomeError, 'not assigned'):
            self.flow.run('next', 'execute')
        self.assertFalse(self.owner.sent)

    def test_sleeping_bind_is_passive_and_next_resumes_only_the_bound_session(self):
        self.store.set_oh_stage(self.step, 'aim')
        self.owner.row.update(ready=False, resumable=True)
        self.flow.run('bind')
        self.assertEqual(self.registry.conversation_step('', SID), (self.step, str(self.store.root)))
        self.assertTrue(self.owner.row['resumable'])
        self.assertFalse(self.owner.sent)
        self.assertFalse(self.node().get('request'))
        with patch.dict(self.owner.row, sessionId='changed'):
            with self.assertRaisesRegex(OutcomeError, 'not assigned'):
                self.flow.run('next')
        self.flow.run('next')
        self.assertEqual(self.owner.sent, ['problem-space'])

    def test_a_hold_or_unverified_sleep_is_not_a_resumable_session(self):
        for hold in (dict(reason='Sleep'), dict(resumable='yes'), dict(state='question', resumable=True)):
            with self.subTest(hold=hold), patch.dict(self.owner.row, ready=False, **hold):
                with self.assertRaises(OutcomeError):
                    self.flow.run('bind')
        self.assertFalse(self.node().get('refs'))
        self.assertFalse(binding(self.registry, CHAT)[0])

    def test_play_can_resume_but_a_countdown_cannot_reopen_the_session(self):
        self.owner.row.update(ready=False, resumable=True)
        token = self.start()
        def sleep_again(_):
            self.owner.row.update(ready=False, resumable=True)
        with patch('outcomes_core.chat_workflow.time.sleep', side_effect=sleep_again):
            self.flow.monitor(token)
        self.assertEqual(self.owner.sent, ['aim'])
        self.assertTrue(self.owner.row['resumable'])
        self.assertIn('did not confirm', self.node()['autopilotWait'])

    def test_another_session_or_busy_owner_is_never_steered(self):
        self.flow.run('bind')
        for change in (dict(ready=False), dict(sessionId='replaced'), dict(id='bbbbbbbbbbbb')):
            with self.subTest(change=change), patch.dict(self.owner.row, change):
                with self.assertRaises(OutcomeError):
                    self.flow.run('next')
        self.assertFalse(self.owner.sent)
        self.assertFalse(self.node().get('request'))

    def test_no_duplicate_delivery_by_the_bound_omp_extension(self):
        self.flow.run('bind')
        self.flow.run('next', 'problem-statement')
        self.assertFalse(flow.due(self.store, self.step, taken_by=SID, turn_end=True)['due'])
        self.flow.run('next')
        self.assertEqual(self.owner.sent, ['problem-statement', 'solution-space'])

    def test_unconfirmed_post_is_not_a_receipt_or_an_automatic_retry(self):
        self.flow.run('bind')
        get = self.owner.worker_request
        def refuse(path, body):
            if body:
                raise TetherError('timeout', started=None)
            return get(path)
        with patch.object(self.owner, 'worker_request', side_effect=refuse):
            with self.assertRaisesRegex(OutcomeError, 'did not confirm'):
                self.flow.run('play')
        self.assertFalse(self.node().get('autopilot'))
        self.assertFalse(self.node().get('request'))
        self.flow.run('next', 'solution-space')
        self.assertEqual(self.owner.sent, ['solution-space'])

    @patch.object(flow, 'AUTOPILOT_DELAY', 0)
    def test_autopilot_follows_recorded_stages_and_only_explicit_ship_sends(self):
        token = self.start()
        self.flow.monitor(token)
        self.assertEqual(self.owner.sent, list(flow.AUTOPILOT_STAGE_ORDER[:-1]))
        self.assertIn('ship', self.node()['autopilotWait'].lower())
        with self.assertRaisesRegex(OutcomeError, 'Ship'):
            self.flow.run('next')
        self.flow.run('next', 'ship')
        self.assertEqual(self.owner.sent[-1], 'ship')
        self.assertFalse(self.node().get('autopilot'))

    def test_decision_at_turn_end_and_clearing_it_does_not_resume_by_itself(self):
        token = self.start()
        self.store.record_checkpoint(self.step, session_id=SID, host_id='here', open_blocker='Which build?')
        self.flow.monitor(token)
        self.assertIn('Which build?', self.node()['autopilotWait'])
        with self.assertRaisesRegex(OutcomeError, 'Which build'):
            self.flow.run('next')
        self.flow.run('pause')
        self.assertEqual(self.owner.sent, ['aim'])

    def test_pause_during_countdown_cancels_only_the_next_turn(self):
        token = self.start()
        with patch('outcomes_core.chat_workflow.time.sleep', side_effect=lambda _: self.flow.run('pause')):
            self.flow.monitor(token)
        self.assertFalse(self.node().get('autopilot'))
        self.assertEqual(self.owner.sent, ['aim'])
        self.assertEqual(self.node()['request']['id'], token)

    def test_phone_message_during_delay_wins_and_stale_receipt_never_advances(self):
        token = self.start()
        with patch('outcomes_core.chat_workflow.time.sleep', side_effect=lambda _: self.owner.row.update(n=100)):
            self.flow.monitor(token)
        self.assertEqual(self.node()['request']['id'], token)
        self.assertIn('did not confirm', self.node()['autopilotWait'])
        self.owner.row.update(requestId='other-turn')
        self.flow.monitor(token)
        self.assertIn('stopped or changed', self.node()['autopilotWait'])
        self.assertEqual(self.owner.sent, ['aim'])

    def test_rebind_while_waiting_and_parent_pause_prevent_dispatch(self):
        token = self.start()
        other = self.store.create_outcome('Child', parent_id=self.step)['outcome']['id']
        child = ChatWorkflow(self.store, self.registry, CHAT, other, self.owner)
        child.run('bind')
        self.flow.monitor(token)
        self.assertIn('not assigned', self.node()['autopilotWait'])
        self.store.record_checkpoint(self.step, session_id=SID, host_id='here', open_blocker='Check this first')
        with self.assertRaisesRegex(OutcomeError, 'Check this first'):
            child.run('next')
        self.assertEqual(self.owner.sent, ['aim'])
