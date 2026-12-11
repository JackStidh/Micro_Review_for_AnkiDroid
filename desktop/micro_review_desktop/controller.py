"""Micro Review Desktop: every so often, a few cards over whatever you're doing on the PC.

Runs inside Anki: in the tray, started with Windows. Counts the time the PC is actually used (input in the last 30
seconds); after the interval, asks for a few cards (prompt.py) unless a game is running, Anki is snoozed or the PC is
offline. While the PC is used, tells the phone (Micro Review Focus) to pause, through the relay (relay.py).

Syncs with AnkiWeb before the cards (the phone's latest answers, so a card isn't reviewed twice) and after them, in
the background, without Anki's sync window; after a sync it tells the phone, which then syncs too.
"""
from __future__ import annotations

import datetime
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from aqt import gui_hooks
from aqt.qt import QAction, QIcon, QMenu, QSystemTrayIcon, QTimer

from . import relay, rules, store, windows

ADDON = __name__.split(".")[0]
TICK_MS = 5000
ONLINE_CHECK_SECONDS = 60
GAME_CHECK_SECONDS = 30
# Cards shortly after a sync don't need another one first.
PULL_MAX_AGE_SECONDS = 60

DEFAULTS = {
    "interval_minutes": 20,
    "cards_per_prompt": 5,
    "decks": [],
    "pass_fail_only": True,
    "show_intervals": True,
    "play_audio": False,
    "skips_per_day": 1,
    "require_internet": True,
    "input_within_seconds": 30,
    "pause_phone_while_in_use": True,
    "phone_pause_minutes": 5,
    "gaming_shutoff": True,
    "game_processes": ["Minecraft.Windows.exe", "javaw.exe:Minecraft"],
    "fullscreen_counts_as_game": True,
    "browsers": ["chrome.exe", "msedge.exe", "firefox.exe", "opera.exe", "brave.exe", "vivaldi.exe"],
    "start_with_windows": True,
    "start_hidden": True,
    "keep_running_when_closed": True,
    "sync_after_cards": True,
    "morning_hour": 7,
    "stand_up_minutes": 25,
    "spell_minutes": 30,
    "distractions": ["YouTube", "Reddit", "TikTok", "Instagram", "Twitter", "/ X", "Facebook", "Twitch", "9GAG", "Netflix"],
}  # type: Dict[str, Any]


class Controller:
    def __init__(self, mw):
        self.mw = mw
        self.state = store.load()
        self.clock = rules.ActiveClock()
        self.sitting = rules.SittingClock()
        self.break_prompt = None
        self.break_shown_at = 0.0
        self.distraction = rules.DistractionClock()
        self.spell_prompt = None
        self.spell_window = None
        self.break_later_until = 0.0
        self.phone = rules.PhonePause()
        self.prompt = None
        self.tray = None  # type: Optional[QSystemTrayIcon]
        self.online = None  # type: Optional[bool]
        self.online_checked = 0.0
        self.game = None  # type: Optional[str]
        self.game_checked = 0.0
        self.phone_busy = False
        self.phone_retry_at = 0.0
        self.syncing = False
        self.sync_again = None  # type: Optional[bool]
        self.synced_at = -1e9
        self.pull_tried_at = -1e9
        self.own_sync_finishing = False
        self.allow_quit = False
        self.hidden_once = False
        self.last_tick = time.monotonic()
        self.timer = QTimer(mw)
        self.timer.timeout.connect(self.tick)

    # Settings and state

    def cfg(self) -> Dict[str, Any]:
        return rules.sanitize_config(self.mw.addonManager.getConfig(ADDON), DEFAULTS)

    def save_cfg(self, config: Dict[str, Any]) -> None:
        config = dict(config)
        config.pop("idle_after_seconds", None)  # Replaced by input_within_seconds.
        self.mw.addonManager.writeConfig(ADDON, config)
        self.apply_autostart()

    def _save_state(self) -> None:
        try:
            store.save(self.state)
        except OSError as error:
            store.log("can't save state: %r" % error)

    def pairing_code(self) -> str:
        code = self.state.get("pairing_code")
        if not code:
            code = rules.new_pairing_code()
            self.state["pairing_code"] = code
            self._save_state()
        return code

    def new_pairing_code(self) -> str:
        self.state["pairing_code"] = rules.new_pairing_code()
        self._save_state()
        self.phone = rules.PhonePause(pause_seconds=self.cfg()["phone_pause_minutes"] * 60)
        return self.state["pairing_code"]

    def skips_left(self) -> int:
        today = datetime.date.today().isoformat()
        return rules.skips_left(self.cfg()["skips_per_day"], self.state.get("skip_day"), self.state.get("skips_used", 0), today)

    def use_skip(self) -> bool:
        if self.skips_left() <= 0:
            return False
        today = datetime.date.today().isoformat()
        used = self.state.get("skips_used", 0) if self.state.get("skip_day") == today else 0
        self.state["skip_day"] = today
        self.state["skips_used"] = used + 1
        self._save_state()
        return True

    def snoozed_until(self) -> float:
        """The end of the snooze, or 0 when none holds (none holds from midnight to 8:00)."""
        until = float(self.state.get("snooze_until", 0) or 0)
        return until if rules.snooze_holds(until, time.time(), datetime.datetime.now().hour) else 0.0

    def can_snooze(self) -> bool:
        return not rules.snooze_blocked(datetime.datetime.now().hour)

    def snooze(self, minutes: Optional[int]) -> None:
        """For `minutes`, or until tomorrow morning when None. Not from midnight to 8:00."""
        if not self.can_snooze():
            store.log("snooze refused: not from midnight to 8:00")
            return
        if minutes is None:
            until = rules.until_morning(datetime.datetime.now(), self.cfg()["morning_hour"]).timestamp()
        else:
            until = time.time() + minutes * 60
        self.state["snooze_until"] = until
        self._save_state()
        store.log("snoozed until %s" % datetime.datetime.fromtimestamp(until).strftime("%a %H:%M"))
        self._update_tray()

    def resume(self) -> None:
        self.state["snooze_until"] = 0
        self._save_state()
        store.log("resumed")
        self._update_tray()

    # Life cycle

    def start(self) -> None:
        cfg = self.cfg()
        self.phone = rules.PhonePause(pause_seconds=cfg["phone_pause_minutes"] * 60)
        self.pairing_code()
        self._setup_tray()
        # With Anki's window hidden in the tray, a closing card window is the last one open: Qt would then quit Anki.
        # Anki quits through its own path (File › Exit, the tray's Quit), which doesn't rely on this.
        self.mw.app.setQuitOnLastWindowClosed(False)
        self.apply_autostart()
        self.last_tick = time.monotonic()
        self.timer.start(TICK_MS)
        store.log("started (Anki %s, %s)" % (_anki_version(), "Windows" if windows.IS_WINDOWS else sys.platform))
        if cfg["start_hidden"] and _started_with_windows() and not self.hidden_once and self.tray is not None:
            self.hidden_once = True
            QTimer.singleShot(1500, self.mw.hide)

    def stop(self) -> None:
        self.timer.stop()
        self.mw.app.setQuitOnLastWindowClosed(True)
        # The phone shouldn't stay paused for a PC that is going away.
        seconds = self.phone.final(windows.idle_seconds())
        topic = self._phone_topic()
        if seconds is not None and topic is not None:
            try:
                relay.post_pause(topic, seconds, timeout=3)
            except Exception:
                pass
        if self.prompt is not None:
            self.prompt.finish()

    # The tick

    def tick(self) -> None:
        now = time.monotonic()
        elapsed = now - self.last_tick
        self.last_tick = now
        try:
            self._tick(now, elapsed)
        except Exception as error:
            store.log("tick failed: %r" % error)

    def _tick(self, now: float, elapsed: float) -> None:
        cfg = self.cfg()
        idle = windows.idle_seconds()
        active = idle < cfg["input_within_seconds"]
        self._check_online(now)
        self._tell_phone(idle)
        self._update_tray()
        self._break_tick(now, elapsed, idle, cfg)
        self._spell_tick(now, idle, cfg)
        if self.prompt is not None or self.break_prompt is not None or self.spell_prompt is not None or self.mw.col is None or self.syncing:
            return
        if time.time() < self.snoozed_until():
            return
        if cfg["require_internet"] and not self.online:
            return
        if self._studying_in_anki():
            # Reviewing in Anki itself: that's the point.
            self.clock.reset()
            return
        self.clock.tick(elapsed, active)
        if not self.clock.due(cfg["interval_minutes"]) or not active:
            return
        if cfg["gaming_shutoff"]:
            if now - self.game_checked > GAME_CHECK_SECONDS:
                self._check_game(now)
                return
            if self.game:
                return
        if rules.wants_pull(self._logged_in(), cfg["sync_after_cards"], now, self.synced_at, self.pull_tried_at,
                            PULL_MAX_AGE_SECONDS) and self._can_sync_quietly():
            # The phone's latest answers first; the cards come at a next tick, if you're still there.
            self.pull_tried_at = now
            self.sync_quietly("before cards", tell_phone=False)
            return
        self.show_prompt()

    # Stand-up breaks

    def _break_tick(self, now: float, elapsed: float, idle: float, cfg: Dict[str, Any]) -> None:
        """After `stand_up_minutes` of sitting, a stand-up break, after the cards if they're showing. During a game,
        a tray notification instead: a window on top could knock a full-screen game out."""
        if self.break_prompt is not None:
            if rules.stepped_away(idle, now - self.break_shown_at):
                self.break_done("stepped away")
            return
        self.sitting.tick(elapsed, idle)
        minutes = int(cfg.get("stand_up_minutes", 0) or 0)
        if not self.sitting.due(minutes) or now < self.break_later_until or self.prompt is not None:
            return
        if time.time() < self.snoozed_until():
            return
        if cfg["gaming_shutoff"]:
            if now - self.game_checked > GAME_CHECK_SECONDS:
                self._check_game(now)
                return
            if self.game:
                if self.tray is not None:
                    move = rules.desk_move(int(self.state.get("break_count", 0)))
                    self.tray.showMessage("Time to stand up", "%d minutes sitting. %s: %s" % (
                        self.sitting.minutes(), move.name, move.dose), QSystemTrayIcon.MessageIcon.Information, 8000)
                self.break_later_until = now + 10 * 60
                return
        self.show_break()

    def show_break(self) -> None:
        from .breaks import BreakPrompt

        if self.break_prompt is not None:
            return
        move = rules.desk_move(int(self.state.get("break_count", 0)))
        prompt = BreakPrompt(self, move, max(1, self.sitting.minutes()))
        self.break_prompt = prompt
        self.break_shown_at = time.monotonic()
        try:
            prompt.start()
        except Exception as error:
            store.log("can't show the stand-up break: %r" % error)
            self.break_prompt = None
            prompt.deleteLater()
            self.break_later_until = time.monotonic() + 10 * 60
            return
        store.log("stand-up break: %s" % move.id)

    def break_done(self, how: str) -> None:
        self.state["break_count"] = int(self.state.get("break_count", 0)) + 1
        self._save_state()
        self.sitting.reset()
        store.log("stand-up break done (%s)" % how)
        self._close_break()

    def break_later(self) -> None:
        self.break_later_until = time.monotonic() + 5 * 60
        store.log("stand-up break in 5 min")
        self._close_break()

    def _close_break(self) -> None:
        prompt = self.break_prompt
        self.break_prompt = None
        if prompt is not None:
            prompt.close()

    def break_closed(self, prompt) -> None:
        if self.break_prompt is prompt:
            # Closed some other way (Alt+F4): later, like "5 min".
            self.break_prompt = None
            self.break_later_until = time.monotonic() + 5 * 60

    # The spell breaker

    def _spell_tick(self, now: float, idle: float, cfg: Dict[str, Any]) -> None:
        """A stretch in distracting windows longer than `spell_minutes`: the spell prompt, when nothing else shows.
        During a game, a tray notification instead."""
        if self.spell_prompt is not None:
            return
        hwnd, process, title = windows.foreground_window()
        what = rules.distraction(title, process, cfg.get("distractions") or [])
        self.distraction.tick(now, what, idle)
        minutes = int(cfg.get("spell_minutes", 0) or 0)
        if not self.distraction.due(now, minutes, what is not None):
            return
        if self.prompt is not None or self.break_prompt is not None or time.time() < self.snoozed_until():
            return
        if cfg["gaming_shutoff"] and now - self.game_checked > GAME_CHECK_SECONDS:
            self._check_game(now)
            return
        if cfg["gaming_shutoff"] and self.game:
            if self.tray is not None:
                self.tray.showMessage("Still what you meant to do?", "%d minutes on %s." % (
                    self.distraction.minutes(now), what), QSystemTrayIcon.MessageIcon.Information, 8000)
            self.distraction.more(now)
            return
        from .breaks import SpellPrompt

        self.spell_window = hwnd
        prompt = SpellPrompt(self, what or "", self.distraction.minutes(now), rules.spell_hold_seconds(self.distraction.strikes))
        self.spell_prompt = prompt
        try:
            prompt.start()
        except Exception as error:
            store.log("can't show the spell breaker: %r" % error)
            self.spell_prompt = None
            prompt.deleteLater()
            self.distraction.more(now)
            return
        store.log("spell breaker: %s, %d min" % (what, self.distraction.minutes(now)))

    def spell_close(self) -> None:
        windows.minimize(self.spell_window)
        self.distraction.reset()
        self.state["spells_broken"] = int(self.state.get("spells_broken", 0)) + 1
        self._save_state()
        store.log("spell broken")
        self._close_spell()

    def spell_more(self) -> None:
        self.distraction.more(time.monotonic())
        store.log("spell: 5 more minutes (%d)" % self.distraction.strikes)
        self._close_spell()

    def spell_on_purpose(self) -> None:
        self.distraction.exempt = True
        store.log("spell: on purpose")
        self._close_spell()

    def _close_spell(self) -> None:
        prompt = self.spell_prompt
        self.spell_prompt = None
        if prompt is not None:
            prompt.close()

    def spell_closed(self, prompt) -> None:
        if self.spell_prompt is prompt:
            # Closed some other way: as "5 more minutes".
            self.spell_prompt = None
            self.distraction.more(time.monotonic())

    def _studying_in_anki(self) -> bool:
        return self.mw.state == "review" and self.mw.isVisible() and self.mw.isActiveWindow()

    def _check_online(self, now: float) -> None:
        if now - self.online_checked < ONLINE_CHECK_SECONDS:
            return
        self.online_checked = now

        def done(future) -> None:
            try:
                online = future.result()
            except Exception:
                online = False
            if online != self.online:
                store.log("online" if online else "offline: no cards and no phone pause until the PC is online")
            self.online = online

        self.mw.taskman.run_in_background(relay.is_online, done)

    def _check_game(self, now: float) -> None:
        self.game_checked = now
        cfg = self.cfg()
        game_rules = [r for r in (rules.GameRule.parse(e) for e in cfg["game_processes"]) if r is not None]

        def done(future) -> None:
            try:
                reason = rules.game_reason(future.result(), game_rules, cfg["fullscreen_counts_as_game"], cfg["browsers"])
            except Exception as error:
                store.log("game check failed: %r" % error)
                reason = None
            if reason != self.game:
                store.log("game: %s, cards wait" % reason if reason else "no game")
            self.game = reason
            # Checked: if nothing is in the way, the next tick shows the cards.

        self.mw.taskman.run_in_background(windows.game_signs, done)

    # The phone

    def _phone_topic(self) -> Optional[str]:
        cfg = self.cfg()
        if not cfg["pause_phone_while_in_use"]:
            return None
        return rules.topic(self.pairing_code())

    def _tell_phone(self, idle: float) -> None:
        topic = self._phone_topic()
        if topic is None or self.phone_busy or not self.online or time.time() < self.phone_retry_at:
            return
        now = time.time()
        seconds = self.phone.message(now, idle)
        if seconds is None:
            return
        self.phone_busy = True

        def done(future) -> None:
            self.phone_busy = False
            try:
                future.result()
                self.phone.sent(now, idle)
            except Exception as error:
                store.log("couldn't tell the phone: %r" % error)
                self.phone_retry_at = time.time() + 60

        self.mw.taskman.run_in_background(lambda: relay.post_pause(topic, seconds), done)

    # The cards

    def show_prompt(self, session: bool = False) -> None:
        """The prompt's cards, or (`session`) cards for as long as wanted."""
        from .prompt import PROMPT, SESSION, CardPrompt

        if self.prompt is not None or self.mw.col is None:
            return
        cfg = self.cfg()
        prompt = CardPrompt(self, SESSION if session else PROMPT, cfg["cards_per_prompt"])
        self.prompt = prompt
        try:
            shown = prompt.start()
        except Exception as error:
            store.log("can't show cards: %r" % error)
            shown = False
        if not shown:
            self.prompt = None
            prompt.deleteLater()
            self.clock.reset()
            store.log("cards due, but nothing to review")
            return
        store.log("cards shown" if not session else "study session started")

    def prompt_closed(self, answered: int) -> None:
        self.prompt = None
        self.clock.reset()
        store.log("cards done: %d answered" % answered)
        if hasattr(self.mw, "reset"):
            try:
                self.mw.reset()
            except Exception:
                pass
        if answered and self.cfg()["sync_after_cards"]:
            QTimer.singleShot(1500, lambda: self.sync_quietly("after cards", tell_phone=True))
        self._update_tray()

    # Syncing

    def _logged_in(self) -> bool:
        try:
            return bool(self.mw.pm.sync_auth())
        except Exception:
            return False

    def _can_sync_quietly(self) -> bool:
        """Anki 2.1.66 and later sync collection and media in one backend call (older ones: Anki's own sync)."""
        try:
            import inspect

            return len(inspect.signature(self.mw.col.sync_collection).parameters) >= 2
        except Exception:
            return False

    def sync_quietly(self, reason: str, tell_phone: bool) -> None:
        """Syncs with AnkiWeb in the background: no sync window, nothing comes to the front.

        A full sync (asked for by AnkiWeb after a note type change, for example) isn't done here: it needs a choice,
        so it's left to Anki's Sync button, with a message in the tray. `tell_phone`: the PC's answers are new, the
        phone syncs to get them.
        """
        if self.mw.col is None or not self._logged_in():
            return
        if self.syncing:
            self.sync_again = bool(self.sync_again) or tell_phone
            return
        if not self._can_sync_quietly():
            if self.prompt is None:
                try:
                    self.mw.on_sync_button_clicked()
                except Exception as error:
                    store.log("sync failed: %r" % error)
            return
        auth = self.mw.pm.sync_auth()
        try:
            media = bool(self.mw.pm.media_syncing_enabled())
        except Exception:
            media = False
        col = self.mw.col
        self.syncing = True
        gui_hooks.sync_will_start()

        def done(future) -> None:
            self.syncing = False
            synced = False
            try:
                out = future.result()
                self.mw.pm.set_host_number(out.host_number)
                if out.new_endpoint:
                    self.mw.pm.set_current_sync_url(out.new_endpoint)
                if out.required == out.NO_CHANGES:
                    synced = True
                    self.synced_at = time.monotonic()
                    if media:
                        self.mw.media_syncer.start_monitoring()
                else:
                    store.log("sync (%s): AnkiWeb asks for a full sync, left to Anki's Sync button" % reason)
                    if self.tray is not None:
                        self.tray.showMessage("Micro Review", "AnkiWeb asks for a full sync: open Anki and click Sync.")
            except Exception as error:
                store.log("sync (%s) failed: %r" % (reason, error))
                _forget_bad_login(self.mw, error)
            if self.mw.col is not None:
                try:
                    self.mw.col._load_scheduler()  # The scheduler version may have changed.
                    self.mw.col.models._clear_cache()
                    self.own_sync_finishing = True
                    gui_hooks.sync_did_finish()
                    self.mw.reset()
                except Exception as error:
                    store.log("after sync: %r" % error)
                finally:
                    self.own_sync_finishing = False
            if synced and tell_phone:
                self.tell_phone_synced()
            again, self.sync_again = self.sync_again, None
            if again is not None:
                QTimer.singleShot(1000, lambda: self.sync_quietly("again", tell_phone=again))

        self.mw.taskman.run_in_background(lambda: col.sync_collection(auth, media), done)

    def on_anki_synced(self) -> None:
        """A sync from Anki itself (its button, or at opening and closing): it may carry answers given in Anki."""
        if not self.own_sync_finishing:
            self.tell_phone_synced()

    def tell_phone_synced(self) -> None:
        """Tells the phone the PC's answers are on AnkiWeb, with the cards reviewed since the last time: the phone
        passes over them until it syncs, which it can only do as its next card screen closes."""
        if not self.online or self.mw.pm is None:
            return
        topic = rules.sync_topic(self.pairing_code())
        now_ms = int(time.time() * 1000)
        cards: List[Tuple[int, int]] = []
        if self.mw.col is not None:
            since = rules.reviews_since(self.state.get("told_phone_ms"), now_ms)
            try:
                cards = [
                    (int(nid), int(ordinal))
                    for nid, ordinal in self.mw.col.db.all(
                        "select c.nid, c.ord from revlog r join cards c on c.id = r.cid where r.id > ? order by r.id desc limit ?",
                        since,
                        rules.SYNCED_CARDS_MAX * 3,
                    )
                ]
            except Exception as error:
                store.log("couldn't list the reviews for the phone: %r" % error)
        message = rules.synced_message(cards)

        def done(future) -> None:
            try:
                future.result()
                self.state["told_phone_ms"] = now_ms
                self._save_state()
            except Exception as error:
                store.log("couldn't tell the phone about the sync: %r" % error)

        self.mw.taskman.run_in_background(lambda: relay.post_synced(topic, message), done)

    # Status

    def status(self) -> str:
        cfg = self.cfg()
        snooze = self.snoozed_until()
        if time.time() < snooze:
            return "Snoozed until %s" % datetime.datetime.fromtimestamp(snooze).strftime("%a %H:%M")
        if cfg["require_internet"] and self.online is False:
            return "Offline: paused"
        if self.game:
            return "Game running (%s): cards wait" % self.game
        status = "Cards in %d min of use" % self.clock.minutes_left(cfg["interval_minutes"])
        stand_up = int(cfg.get("stand_up_minutes", 0) or 0)
        if stand_up:
            status += ", stand up in %d min" % max(0, stand_up - self.sitting.minutes())
        return status

    # Tray, window and Windows

    def _setup_tray(self) -> None:
        if self.tray is not None or not QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon = self.mw.windowIcon()
        if icon.isNull():
            icon = QIcon(":/icons/anki.png")
        tray = QSystemTrayIcon(icon, self.mw)
        menu = QMenu(self.mw)
        self.status_action = QAction("", menu)
        self.status_action.setEnabled(False)
        menu.addAction(self.status_action)
        menu.addSeparator()
        add_action(menu, "Study now", lambda: self.show_prompt(session=True))
        snooze = menu.addMenu("Snooze")
        for label, minutes in (("15 minutes", 15), ("1 hour", 60), ("3 hours", 180)):
            add_action(snooze, label, lambda m=minutes: self.snooze(m))
        add_action(snooze, "Until tomorrow", lambda: self.snooze(None))
        self.resume_action = add_action(menu, "Resume", self.resume)
        menu.addSeparator()
        add_action(menu, "Open Anki", self.open_anki)
        add_action(menu, "Micro Review settings…", self.open_settings)
        menu.addSeparator()
        add_action(menu, "Quit Anki", self.quit)
        tray.setContextMenu(menu)
        tray.activated.connect(self._tray_activated)
        tray.show()
        self.tray = tray
        self._update_tray()

    def _tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.open_anki()

    def _update_tray(self) -> None:
        if self.tray is None:
            return
        status = self.status()
        self.tray.setToolTip("Micro Review: " + status)
        self.status_action.setText(status)
        self.resume_action.setVisible(time.time() < self.snoozed_until())

    def open_anki(self) -> None:
        self.mw.show()
        self.mw.showNormal()
        self.mw.raise_()
        self.mw.activateWindow()

    def open_settings(self) -> None:
        from .settings import SettingsDialog

        SettingsDialog(self).exec()

    def quit(self) -> None:
        self.allow_quit = True
        self.mw.close()

    def close_event(self, original, event) -> None:
        """The window's close button hides it in the tray; File › Exit, Quit and Windows shutting down still quit."""
        cfg = self.cfg()
        if (
            not self.allow_quit
            and cfg["keep_running_when_closed"]
            and self.tray is not None
            and event.spontaneous()
            and self.mw.state != "profileManager"
        ):
            event.ignore()
            self.mw.hide()
            if not self.state.get("told_tray"):
                self.tray.showMessage("Micro Review", "Anki keeps running here, for your cards. Quit it from this icon.")
                self.state["told_tray"] = True
                self._save_state()
            return
        original(event)

    def apply_autostart(self) -> None:
        if not windows.IS_WINDOWS or self.mw.pm is None or not getattr(self.mw.pm, "name", None):
            return
        wanted = windows.autostart_command(self.mw.pm.name) if self.cfg()["start_with_windows"] else None
        if wanted is None and self.cfg()["start_with_windows"]:
            return  # Not Anki's installed program: nothing to start.
        if windows.autostart() != wanted:
            if windows.set_autostart(wanted):
                store.log("start with Windows: %s" % ("on" if wanted else "off"))


def add_action(menu, text: str, handler) -> QAction:
    """A menu entry, in a way that works with both Qt5 and Qt6 builds of Anki."""
    action = QAction(text, menu)
    action.triggered.connect(lambda *_: handler())
    menu.addAction(action)
    return action


def _forget_bad_login(mw, error: Exception) -> None:
    """As Anki does: a refused login is forgotten, so Anki asks for it again."""
    try:
        from anki.errors import SyncError, SyncErrorKind

        if isinstance(error, SyncError) and error.kind is SyncErrorKind.AUTH:
            mw.pm.clear_sync_auth()
    except Exception:
        pass


def _started_with_windows() -> bool:
    """The autostart command names the profile (-p); opening Anki by hand doesn't."""
    return any(arg in ("-p", "--profile") or arg.startswith("--profile=") for arg in sys.argv[1:])


def _anki_version() -> str:
    try:
        from anki.buildinfo import version

        return version
    except Exception:
        return "?"


_controller = None  # type: Optional[Controller]


def setup(mw) -> None:
    global _controller
    controller = Controller(mw)
    _controller = controller

    original = mw.closeEvent
    mw.closeEvent = lambda event: controller.close_event(original, event)
    # Windows signing out or shutting down: quit for real.
    mw.app.commitDataRequest.connect(lambda *_: setattr(controller, "allow_quit", True))

    add_action(mw.form.menuTools, "Micro Review Desktop…", controller.open_settings)
    mw.addonManager.setConfigAction(ADDON, controller.open_settings)

    gui_hooks.profile_did_open.append(controller.start)
    gui_hooks.sync_did_finish.append(controller.on_anki_synced)
    gui_hooks.profile_will_close.append(controller.stop)
