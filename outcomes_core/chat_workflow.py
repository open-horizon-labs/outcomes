"""Run a step in an existing owner-local wm³ chat, never a newly launched agent.

The extension follows the session registry before its next prompt. Tether, not
an extension-injected message, owns the turn so both phone and desktop see it.
The non-numeric targetPane separates these requests from the normal omp poller.
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

from . import flow, refs
from .hydration import HydrationError, SessionRegistry
from .store import OutcomeError, OutcomeStore, ValidationError, can_receive_work, pending_assignment, request_matches
from .tether_client import TetherClient, TetherError


def binding(registry: SessionRegistry, chat: str) -> tuple[str, str, str]:
    """A reference (or an old chat entry without a session) isn't an assignment."""
    matches = [(entry['store'], step, entry['sessionId'])
               for step, entries in registry.all().items() for entry in entries
               if entry.get('tetherChatId') == chat and entry.get('sessionId') and entry.get('store')]
    return matches[0] if len(matches) == 1 else ('', '', '')


def _eligible(store: OutcomeStore, node: dict) -> None:
    if not can_receive_work(node) or pending_assignment(node):
        raise ValidationError('Choose an open, accepted step without a pending agent assignment.')
    for item in [node, *store.ancestors(node['id'])]:
        if item.get('status') == 'archived' or item.get('disposition') in ('candidate', 'deferred', 'rejected'):
            raise ValidationError('Choose an accepted step on an open branch.')
        reason = flow._autopilot_stop(item, flow.open_blocker(store, item['id']))
        if reason:
            raise ValidationError(reason)


class ChatWorkflow:
    def __init__(self, store: OutcomeStore, registry: SessionRegistry, chat: str, step: str, client: TetherClient):
        self.store, self.registry, self.step = store, registry, step
        self.target = refs.normalise('chat:' + chat)
        self.chat = self.target.split(':', 1)[1]
        self.client = client

    def _owner(self, body: dict | None = None) -> dict:
        try:
            reply = self.client.worker_request('/outcomes/chats/' + self.chat, body)
        except TetherError as exc:
            if body is not None:
                raise OutcomeError(f'Tether did not confirm the stage. Check the chat before retrying. {exc}') from exc
            raise OutcomeError('Open this chat on its own Tern machine with an up-to-date Tether. ' + str(exc)) from exc
        if (reply.get('id') != self.chat or not isinstance(reply.get('sessionId'), str)
                or not reply['sessionId'].strip() or type(reply.get('n')) is not int):
            raise OutcomeError('Tether did not identify the existing wm³ session.')
        return reply

    @staticmethod
    def _ready(owner: dict) -> None:
        if owner.get('ready') is not True:
            raise ValidationError(owner.get('reason') or 'Wait for the wm³ chat to be idle and answer any open question.')

    def _assigned(self, node: dict, sid: str) -> None:
        if (self.target not in node.get('refs', []) or
                binding(self.registry, self.chat) != (str(self.store.root), self.step, sid)):
            raise ValidationError('This wm³ session is not assigned to this step. Choose Use this wm³ session again.')

    def _send(self, owner: dict, request: dict, *, resume: bool = False) -> None:
        sid = owner['sessionId']
        token = request['id']
        body = {'sessionId': sid, 'expectedN': owner['n'], 'id': token,
                'text': request['text'] + '\nOutcomes step: ' + self.step}
        if resume:
            body['resume'] = True
        reply = self._owner(body)
        if (reply['sessionId'] != sid or reply.get('requestId') != token or
                reply.get('result') not in ('running', 'completed')):
            raise OutcomeError('The selected wm³ session did not confirm this request. Check the chat before retrying.')
        # The owner accepted this exact turn. The watcher cannot also take it:
        # an omp session has no Tern pane named chat:<id>.
        if not self.store.take_request(self.step, sid, pane_id=self.target):
            raise OutcomeError('The chat accepted the stage but the step changed. Check the chat.')

    def run(self, action: str, stage: str = '') -> dict[str, str]:
        store, step = self.store, self.step
        if action == 'pause':
            # Pause must work without a connection, including while a decision is open.
            with store.exclusive():
                req = store.get_node(step).get('request') or {}
                if req.get('targetPane') != self.target:
                    raise ValidationError('This chat does not own Autopilot on that step.')
                store.set_autopilot(step, False)
            return {'boundStep': step, 'message': 'Autopilot paused. The current turn is not interrupted.'}

        owner = self._owner()
        # Only an explicit stage, Next or Play can opt in to resuming this
        # saved journal. A hold (including an older owner) is not permission.
        resume = (owner.get('resumable') is True and owner.get('ready') is False
                  and owner.get('state') == 'ended')
        if not resume:
            self._ready(owner)
        sid = owner['sessionId']
        with store.exclusive():
            node = store.get_node(step)
            _eligible(store, node)
            prior = node.get('request') or {}
            if node.get('autopilot') and not request_matches(prior, self.target, sid):
                raise ValidationError('Pause the other agent’s Autopilot first.')
            if flow.pending_request(node):
                raise ValidationError('The step already has a queued request. Wait for it or pause Autopilot.')
            if action == 'bind':
                refs.add(store, step, [self.target])
                self.registry.record(step, session_id=sid, tether_chat_id=self.chat, store=store.root, exclusive=True)
                return {'boundStep': step, 'message': 'Using this wm³ session.'}
            self._assigned(node, sid)
            if action == 'play':
                run = flow.play(store, step, pane_id=self.target, session_id=sid)
            elif action == 'next':
                if not stage and flow.next_stage_after(flow.current_stage(node)) == 'ship':
                    raise ValidationError('Choose Ship explicitly when you are ready.')
                run = flow.request_next(store, step, source='tern', stage=stage, pane_id=self.target,
                                        session_id=sid, autopilot=False)
                if not run['requested']:
                    raise ValidationError(run['message'])
            else:
                raise ValidationError('Unknown chat workflow action.')
            try:
                self._send(owner, store.get_node(step)['request'], resume=resume)
            except OutcomeError:
                store.withdraw_request(step, run['requestId'], node)
                raise
        if action == 'play':
            try:
                self._start_monitor(run['requestId'])
            except OSError as exc:
                self._wait(run['requestId'], 'Could not start the Autopilot monitor. Check this turn before resuming.')
                raise OutcomeError('The first stage was sent but Autopilot could not continue.') from exc
        return {'boundStep': step, 'message': f"Sent {flow.stage_words(run['stage'])} to this wm³ session."}

    def _start_monitor(self, token: str) -> None:
        # This is a receipt watcher, not an agent. Survives closing the pane;
        # exits on Pause, a new assignment, a lost receipt, a hold, or Ship.
        subprocess.Popen([sys.executable, '-B', '-m', 'outcomes_core.chat_workflow', str(self.store.root),
                          str(self.registry.path), self.chat, self.step, token, self.client.base_url],
                         cwd=Path(__file__).resolve().parents[1], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _wait(self, token: str, reason: str) -> None:
        with self.store.exclusive():
            node = self.store.get_node(self.step)
            if node.get('autopilot') and (node.get('request') or {}).get('id') == token:
                self.store.set_autopilot_wait(self.step, reason)

    def monitor(self, token: str) -> None:
        store, step = self.store, self.step
        while True:
            try:
                node = store.get_node(step)
                req = node.get('request') or {}
                if (not node.get('autopilot') or req.get('id') != token or not req.get('takenAt')
                        or req.get('targetPane') != self.target or req.get('source') != 'autopilot'):
                    return
                owner = self._owner()
                sid = owner['sessionId']
                if (req.get('targetSession') != sid or owner.get('requestId') != token or
                        owner.get('result') not in ('running', 'completed')):
                    raise ValidationError('The wm³ turn stopped or changed. Check the chat before resuming.')
                self._assigned(node, sid)
                if owner['result'] == 'running':
                    time.sleep(2)
                    continue
                self._ready(owner)
                with store.exclusive():
                    node = store.get_node(step)
                    if not node.get('autopilot') or (node.get('request') or {}).get('id') != token:
                        return
                    _eligible(store, node)
                    due = flow.due(store, step, taken_by=sid, pane_id=self.target, turn_end=True)
                    if 'wakeAt' not in due:
                        return
                    queued = store.get_node(step)['request']
                time.sleep(max(0, due['wakeAt'] - time.time()))
                with store.exclusive():
                    current = store.get_node(step)
                    if not current.get('autopilot') or (current.get('request') or {}).get('id') != queued['id']:
                        return
                    try:
                        _eligible(store, current)
                        self._assigned(current, sid)
                        if flow.next_stage_after(flow.current_stage(current)) != queued['stage'] or queued['stage'] == 'ship':
                            raise ValidationError('The workflow stage changed. Check the step before resuming.')
                        # Use the cursor of the completed turn, not a fresh cursor:
                        # a phone message during the countdown must win.
                        self._send(owner, queued)
                    except (OutcomeError, HydrationError):
                        store.withdraw_request(step, queued['id'], node)
                        raise
                    token = queued['id']
            except (OutcomeError, HydrationError) as exc:
                self._wait(token, str(exc))
                return


if __name__ == '__main__':
    root, sessions, chat, step, token, base = sys.argv[1:]
    ChatWorkflow(OutcomeStore(root, initialize=False), SessionRegistry(sessions), chat, step,
                 TetherClient(base, timeout=6)).monitor(token)
