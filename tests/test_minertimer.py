"""Tests ohne Mac: System, Uhr und Benutzer werden simuliert.

Aufruf: python3 -m unittest discover -s tests
"""
import datetime as dt
import json
import os
import pwd
import signal
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import minertimer as mt  # noqa: E402

FORGE = ("/Users/kid/Documents/curseforge/minecraft/Install/java/java-runtime-delta/Contents/Home/bin/java "
         "-XstartOnFirstThread -Xss1M -cp /x/forge.jar net.minecraftforge.bootstrap.ForgeBootstrap "
         "--version forge-61.2.0 --gameDir /Users/kid/Documents/curseforge/minecraft/Instances/Minecraft "
         "--launchTarget forge_client")
VANILLA = ("/Users/kid/Library/Application Support/minecraft/runtime/java-runtime-gamma/mac-os/"
           "java-runtime-gamma/jre.bundle/Contents/Home/bin/java -Xmx2G -cp a.jar "
           "net.minecraft.client.main.Main --username kid --version 1.21.4 --assetIndex 19")
MAVEN = "/Users/kid/tools/jdk-17/bin/java -classpath plexus-classworlds.jar org.codehaus.classworlds.Launcher clean package"
LAUNCHER = "/Applications/CurseForge.app/Contents/MacOS/CurseForge --type=renderer minecraft"


class FakeSystem:
    def __init__(self):
        self.procs = []
        self.console = 1000
        self.idle = 0.0
        self.killed = []
        self.notes = []
        self.dead = set()

    def processes(self):
        return [p for p in self.procs if p[0] not in self.dead]

    def console_uid(self):
        return self.console

    USERS = {"kid": 1000, "bro": 1001, "dad": 1002, "other": 2000}
    ADMINS = {"dad"}

    def uid_of(self, name):
        return self.USERS.get(name)

    def name_of(self, uid):
        return {v: k for k, v in self.USERS.items()}.get(uid, str(uid))

    def is_admin(self, name):
        return name in self.ADMINS

    def idle_seconds(self):
        return self.idle

    def alive(self, pid):
        return pid not in self.dead

    def kill(self, pid, sig):
        self.killed.append((pid, sig))

    def notify(self, user, uid, title, message, speak=None):
        self.notes.append((user, title, message))


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def make(conf_text, start=dt.datetime(2026, 11, 3, 15, 0, 0)):
    d = tempfile.mkdtemp()
    path = os.path.join(d, "t.conf")
    with open(path, "w") as f:
        f.write(conf_text)
    cfg = mt.Config(path)
    store = mt.Store(os.path.join(d, "state"))
    sysm = FakeSystem()
    clock = Clock(start.timestamp())
    timer = mt.Timer(cfg, store, sysm, clock=clock,
                     today=lambda: dt.date.fromtimestamp(clock.t))
    return timer, sysm, clock, store, path


CONF = """
[general]
language = de
interval = 15
idle_seconds = 180
warn_minutes = 10,5,1
kill_grace = 20

[user kid]
weekday_minutes = 30
weekend_minutes = 60
"""

FAKE_PW = mock.Mock(pw_uid=1000)


def run(timer, clock, seconds, step=15):
    for _ in range(int(seconds // step)):
        clock.t += step
        timer.tick()


@mock.patch.object(pwd, "getpwnam", return_value=FAKE_PW)
class TimerTests(unittest.TestCase):
    def test_detection(self, _):
        self.assertTrue(mt.is_minecraft(FORGE))
        self.assertTrue(mt.is_minecraft(VANILLA))
        self.assertFalse(mt.is_minecraft(MAVEN))
        self.assertFalse(mt.is_minecraft(LAUNCHER))
        self.assertFalse(mt.is_minecraft("vi /Users/kid/minecraft/notes.txt"))

    def test_counts_only_when_active(self, _):
        timer, s, clock, store, _ = make(CONF)
        s.procs = [(500, 1000, FORGE)]
        timer.tick()
        run(timer, clock, 600)
        used = store.user("kid", timer.today())["used"]
        self.assertAlmostEqual(used, 600, delta=1)
        # Idle: zählt nicht
        s.idle = 600
        run(timer, clock, 600)
        self.assertAlmostEqual(store.user("kid", timer.today())["used"], used, delta=1)
        # anderer Benutzer am Bildschirm: zählt nicht
        s.idle = 0
        s.console = 2000
        run(timer, clock, 600)
        self.assertAlmostEqual(store.user("kid", timer.today())["used"], used, delta=1)
        # Spiel eines anderen Benutzers zählt nicht für kid
        s.console = 1000
        s.procs = [(501, 2000, FORGE)]
        run(timer, clock, 300)
        self.assertAlmostEqual(store.user("kid", timer.today())["used"], used, delta=1)

    def test_sleep_gap_not_counted(self, _):
        timer, s, clock, store, _ = make(CONF)
        s.procs = [(500, 1000, FORGE)]
        timer.tick()
        clock.t += 3 * 3600   # Mac hat geschlafen
        timer.tick()
        self.assertEqual(store.user("kid", timer.today())["used"], 0)

    def test_warnings_and_kill(self, _):
        timer, s, clock, store, _ = make(CONF)
        s.procs = [(500, 1000, FORGE)]
        timer.tick()
        run(timer, clock, 30 * 60 - 15)
        warn_texts = [n[2] for n in s.notes if "endet in" in n[2]]
        self.assertEqual(len(warn_texts), 3, warn_texts)
        self.assertEqual(s.killed, [])
        run(timer, clock, 30)
        self.assertIn((500, signal.SIGTERM), s.killed)
        run(timer, clock, 30)
        self.assertIn((500, signal.SIGKILL), s.killed)
        # Neustart nach Ablauf wird direkt beendet
        s.dead.add(500)
        s.procs.append((600, 1000, VANILLA))
        clock.t += 15
        timer.tick()
        self.assertIn((600, signal.SIGTERM), s.killed)
        # Maven-Build bleibt unberührt
        s.procs.append((700, 1000, MAVEN))
        run(timer, clock, 60)
        self.assertFalse(any(k[0] == 700 for k in s.killed))

    def test_bonus_unblocks(self, _):
        timer, s, clock, store, _ = make(CONF)
        s.procs = [(500, 1000, FORGE)]
        timer.tick()
        run(timer, clock, 31 * 60)
        self.assertTrue(s.killed)
        s.killed.clear()
        s.dead.add(500)
        timer.set_bonus("kid", 15, add=True)
        s.procs = [(800, 1000, FORGE)]
        run(timer, clock, 10 * 60)
        self.assertEqual(s.killed, [])
        self.assertEqual(timer.snapshot["kid"]["status"], "spielt")

    def test_stop_now_and_bonus(self, _):
        timer, s, clock, store, _ = make(CONF)
        s.procs = [(500, 1000, FORGE)]
        timer.tick()
        run(timer, clock, 5 * 60)
        timer.stop_now("kid")
        timer.tick()
        self.assertIn((500, signal.SIGTERM), s.killed)
        self.assertEqual(timer.snapshot["kid"]["status"], "gestoppt")
        self.assertEqual(timer.snapshot["kid"]["remaining_min"], 0)
        self.assertTrue(any(n[2] == "Minecraft wurde beendet." for n in s.notes))
        # Neustart wird ebenfalls beendet
        s.killed.clear(); s.dead.add(500); s.procs = [(600, 1000, FORGE)]
        run(timer, clock, 15)
        self.assertIn((600, signal.SIGTERM), s.killed)
        # +30 gibt genau 30 min frei, nicht die alte Restzeit dazu
        s.killed.clear(); s.dead.add(600); s.procs = [(700, 1000, FORGE)]
        timer.set_bonus("kid", 30, add=True)
        timer.tick()
        self.assertAlmostEqual(timer.snapshot["kid"]["remaining_min"], 30, delta=0.5)
        run(timer, clock, 29 * 60)
        self.assertEqual(s.killed, [])
        run(timer, clock, 90)
        self.assertIn((700, signal.SIGTERM), s.killed)
        # Zustand übersteht Neustart
        store2 = mt.Store(store.state_dir)
        self.assertTrue(store2.data["users"]["kid"]["forfeit"] > 0)

    def test_stop_now_new_day_resets(self, _):
        timer, s, clock, store, _ = make(CONF)
        timer.stop_now("kid")
        clock.t += 24 * 3600
        timer.tick()
        self.assertEqual(timer.snapshot["kid"]["remaining_min"], 30)  # Mittwoch = Schultag

    def test_weekend_and_holiday(self, _):
        timer, s, clock, store, _ = make(CONF, start=dt.datetime(2026, 11, 7, 10, 0))  # Samstag
        st = store.user("kid", timer.today())
        self.assertEqual(timer.allowed("kid", st), 3600)
        timer2, *_ = make(CONF.replace("[user kid]", "holidays = 2026-12-21..2027-01-06\n\n[user kid]"),
                          start=dt.datetime(2026, 12, 22, 10, 0))
        st2 = timer2.store.user("kid", timer2.today())
        self.assertEqual(timer2.allowed("kid", st2), 3600)

    def test_new_day_resets(self, _):
        timer, s, clock, store, _ = make(CONF, start=dt.datetime(2026, 11, 3, 23, 50))
        s.procs = [(500, 1000, FORGE)]
        timer.tick()
        run(timer, clock, 9 * 60)
        self.assertGreater(store.user("kid", timer.today())["used"], 500)
        run(timer, clock, 120)
        self.assertEqual(timer.today(), dt.date(2026, 11, 4))
        self.assertLess(store.user("kid", timer.today())["used"], 200)

    def test_curfew(self, _):
        timer, s, clock, store, _ = make(CONF.replace("weekend_minutes = 60", "weekend_minutes = 60\ncurfew = 20:30-07:00"),
                                         start=dt.datetime(2026, 11, 3, 20, 20))
        s.procs = [(500, 1000, FORGE)]
        timer.tick()
        st = store.user("kid", timer.today())
        self.assertAlmostEqual(timer.remaining("kid", st), 600, delta=1)
        run(timer, clock, 11 * 60)
        self.assertIn((500, signal.SIGTERM), s.killed)
        self.assertEqual(timer.snapshot["kid"]["status"], "gesperrt (Sperrzeit)")

    def test_disabled_counts_but_never_kills(self, _):
        timer, s, clock, store, _ = make(CONF)
        timer.set_override("kid", "enabled", "OFF")
        s.procs = [(500, 1000, FORGE)]
        timer.tick()
        run(timer, clock, 40 * 60)
        self.assertEqual(s.killed, [])
        self.assertGreater(store.user("kid", timer.today())["used"], 30 * 60)

    def test_override_dropped_when_file_changes(self, _):
        timer, s, clock, store, path = make(CONF)
        timer.set_override("kid", "weekday_minutes", "45")
        self.assertEqual(timer.setting("kid", "weekday_minutes"), 45)
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:
            f.write(text.replace("weekday_minutes = 30", "weekday_minutes = 60"))
        timer.cfg = mt.Config(path)
        self.assertEqual(timer.setting("kid", "weekday_minutes"), 60)

    def test_state_survives_restart(self, _):
        timer, s, clock, store, path = make(CONF)
        s.procs = [(500, 1000, FORGE)]
        timer.tick()
        run(timer, clock, 300)
        store2 = mt.Store(store.state_dir)
        self.assertAlmostEqual(store2.user("kid", timer.today())["used"], 300, delta=1)


MULTI = CONF.replace("[user kid]", "[user kid]\naccounts = *")


@mock.patch.object(pwd, "getpwnam", return_value=FAKE_PW)
class AccountTests(unittest.TestCase):
    def test_second_account_shares_budget(self, _):
        timer, s, clock, store, _ = make(CONF.replace("[user kid]", "[user kid]\naccounts = other"))
        s.console = 2000
        s.procs = [(600, 2000, FORGE)]
        timer.tick()
        run(timer, clock, 600)
        self.assertAlmostEqual(store.user("kid", timer.today())["used"], 600, delta=1)
        self.assertEqual(timer.snapshot["kid"]["account"], "other")
        self.assertEqual(s.notes[0][0], "other")   # message goes to the account in use
        # switch back to the main account: same budget continues
        s.console = 1000
        s.procs = [(601, 1000, FORGE)]
        run(timer, clock, 20 * 60 + 30)
        self.assertIn((601, signal.SIGTERM), s.killed)
        self.assertEqual(timer.snapshot["kid"]["status"], "gesperrt (Limit)")
        # limit reached: starting in the other account is closed right away
        s.console = 2000
        s.procs = [(602, 2000, FORGE)]
        timer.tick()
        self.assertIn((602, signal.SIGTERM), s.killed)

    def test_wildcard_counts_any_non_admin(self, _):
        timer, s, clock, store, _ = make(MULTI)
        s.console = 1001
        s.procs = [(700, 1001, VANILLA)]
        timer.tick()
        run(timer, clock, 300)
        self.assertAlmostEqual(store.user("kid", timer.today())["used"], 300, delta=1)
        self.assertEqual(timer.snapshot["kid"]["account"], "bro")

    def test_wildcard_skips_admins_and_exempt(self, _):
        timer, s, clock, store, _ = make(MULTI.replace("kill_grace = 20",
                                                       "kill_grace = 20\nexempt_users = other"))
        for uid in (1002, 2000):
            s.console = uid
            s.procs = [(800 + uid, uid, FORGE)]
            timer.tick()
            run(timer, clock, 120)
        self.assertEqual(store.user("kid", timer.today())["used"], 0)
        self.assertEqual(timer.snapshot["kid"]["running"], "OFF")
        # without exempt_admins the admin account counts too
        timer, s, clock, store, _ = make(MULTI.replace("kill_grace = 20",
                                                       "kill_grace = 20\nexempt_admins = false"))
        s.console = 1002
        s.procs = [(900, 1002, FORGE)]
        timer.tick()
        run(timer, clock, 120)
        self.assertAlmostEqual(store.user("kid", timer.today())["used"], 120, delta=1)

    def test_background_session_does_not_count_but_is_closed(self, _):
        timer, s, clock, store, _ = make(MULTI)
        s.console = 1001             # bro in front of the screen without a game
        s.procs = [(950, 1000, FORGE)]  # kid's game left in a background session
        timer.tick()
        run(timer, clock, 600)
        self.assertEqual(store.user("kid", timer.today())["used"], 0)
        timer.stop_now("kid")
        timer.tick()
        self.assertIn((950, signal.SIGTERM), s.killed)

    def test_config_validation(self, _):
        with self.assertRaises(ValueError):
            make(CONF + "\n[user bro]\naccounts = kid\n")
        with self.assertRaises(ValueError):
            make(MULTI + "\n[user bro]\naccounts = *\n")


class MqttSleepTests(unittest.TestCase):
    def _client(self):
        import socket
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        c = mt.MiniMQTT("h", 1883, "", "", "id", "w", "offline")
        c.sock = a
        c.last_send = c.last_recv = c.last_ping = mt.time.time()
        return c

    def test_gap_raises_quiet_error(self):
        c = self._client()
        c.last_loop = mt.time.time() - 600
        with self.assertRaises(mt.MacWasAsleep):
            c.loop(0)
        self.assertFalse(c.connected)

    def test_no_gap_no_error(self):
        c = self._client()
        c.last_loop = mt.time.time() - 5
        c.loop(0)
        self.assertTrue(c.connected)

    @mock.patch.object(pwd, "getpwnam", return_value=FAKE_PW)
    def test_bridge_reconnects_quietly(self, _):
        timer, s, clock, store, path = make(CONF)
        bridge = mt.HomeAssistantBridge(timer.cfg, timer)
        bridge.client = self._client()
        bridge.client.last_loop = mt.time.time() - 600
        bridge.next_try = mt.time.time() + 999
        with self.assertLogs("minertimer", level="DEBUG") as cm:
            bridge.wait(0)
        self.assertTrue(all(r.levelno < 20 for r in cm.records), cm.output)
        self.assertEqual(bridge.next_try, 0.0)
        self.assertGreater(bridge.quiet_until, mt.time.time())


@mock.patch.object(pwd, "getpwnam", return_value=FAKE_PW)
class RetainedSettingsTests(unittest.TestCase):
    """Settings are retained on the broker and come back after every reconnect."""

    def _bridge(self, conf=CONF):
        timer, s, clock, store, path = make(conf)
        bridge = mt.HomeAssistantBridge(timer.cfg, timer)
        bridge.client = mock.Mock(connected=True)
        bridge.ready = True
        return bridge, timer, path

    def _set(self, bridge, key, value):
        bridge.on_message("%s/kid/set/%s" % (bridge.base, key), value)

    def test_retained_value_applied_after_reconnect(self, _):
        bridge, timer, _ = self._bridge()
        self._set(bridge, "enabled", "OFF")
        self.assertFalse(timer.setting("kid", "enabled"))
        self._set(bridge, "enabled", "ON")   # e.g. retained value delivered on reconnect
        self.assertTrue(timer.setting("kid", "enabled"))

    def test_empty_payload_ignored(self, _):
        bridge, timer, _ = self._bridge()
        self._set(bridge, "enabled", "")     # deleted retained message
        self.assertTrue(timer.setting("kid", "enabled"))

    def test_curfew_dash_means_none(self, _):
        bridge, timer, _ = self._bridge()
        self._set(bridge, "curfew", "20:00-07:00")
        self.assertEqual(timer.setting("kid", "curfew"), "20:00-07:00")
        self._set(bridge, "curfew", "-")
        self.assertEqual(timer.setting("kid", "curfew"), "")

    def test_unchanged_value_logs_nothing(self, _):
        bridge, timer, _ = self._bridge()
        self._set(bridge, "weekday_minutes", "45")
        with mock.patch.object(mt.log, "info") as info:   # assertNoLogs needs Python 3.10
            self._set(bridge, "weekday_minutes", "45")
        info.assert_not_called()

    def test_file_wins_over_stale_retained_value(self, _):
        bridge, timer, path = self._bridge()
        self._set(bridge, "weekday_minutes", "45")
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:
            f.write(text.replace("weekday_minutes = 30", "weekday_minutes = 60"))
        timer.cfg = mt.Config(path)
        # the old retained value arrives again after a reconnect: it must not win
        self._set(bridge, "weekday_minutes", "45")
        self.assertEqual(timer.setting("kid", "weekday_minutes"), 60)
        # the file value is put on the broker
        bridge.publish_states()
        bridge.client.publish.assert_any_call(bridge.base + "/kid/set/weekday_minutes", "60",
                                              retain=True)
        self.assertEqual(timer.to_sync, {})
        self._set(bridge, "weekday_minutes", "60")   # our own message comes back
        # a deliberate new change in Home Assistant works again
        self._set(bridge, "weekday_minutes", "45")
        self.assertEqual(timer.setting("kid", "weekday_minutes"), 45)

    def test_discovery_retains_settings_not_buttons(self, _):
        bridge, timer, _ = self._bridge()
        bridge.publish_discovery()
        cfgs = {c.args[0].split("/")[-2]: c.args[1] for c in bridge.client.publish.call_args_list
                if c.args[0].endswith("/config")}
        for key in ("enabled", "curfew", "weekday_minutes", "weekend_minutes"):
            self.assertTrue(cfgs["minertimer_%s_kid_%s" % (bridge.host, key)].get("retain"), key)
        self.assertTrue(cfgs["minertimer_%s_kid_bonus_minutes" % bridge.host].get("retain"))
        for key in ("bonus_15", "stop_now"):
            self.assertFalse(cfgs["minertimer_%s_kid_%s" % (bridge.host, key)].get("retain"), key)

    def test_availability(self, _):
        bridge, timer, _ = self._bridge()
        bridge.publish_discovery()
        cfgs = {c.args[0].split("/")[-2]: c.args[1] for c in bridge.client.publish.call_args_list
                if c.args[0].endswith("/config")}
        for key in mt.SETTING_KEYS + ("bonus_minutes", "online", "data"):
            self.assertNotIn("availability_topic", cfgs["minertimer_%s_kid_%s" % (bridge.host, key)], key)
        for key in ("used", "remaining", "allowed", "status", "playing", "bonus_15", "stop_now"):
            self.assertIn("availability_topic", cfgs["minertimer_%s_kid_%s" % (bridge.host, key)], key)
        # settings are read from where they are written
        for key in mt.SETTING_KEYS + ("bonus_minutes",):
            c = cfgs["minertimer_%s_kid_%s" % (bridge.host, key)]
            self.assertEqual(c["state_topic"], c["command_topic"], key)

    def _published(self, bridge, key):
        return [c.args[1] for c in bridge.client.publish.call_args_list
                if c.args[0] == "%s/kid/set/%s" % (bridge.base, key)]

    def test_nothing_filled_in_before_retained_messages_arrived(self, _):
        bridge, timer, _ = self._bridge()
        bridge.ready, bridge.marker = False, "abc"
        bridge.publish_states()
        self._set(bridge, "weekday_minutes", "75")
        bridge.publish_states()
        self.assertEqual(self._published(bridge, "weekday_minutes"), [])
        self.assertEqual(self._published(bridge, "bonus"), [])
        bridge.on_message(bridge.base + "/bridge/set/ready", "old marker")
        self.assertFalse(bridge.ready)
        bridge.on_message(bridge.base + "/bridge/set/ready", "abc")
        bridge.publish_states()
        self.assertEqual(timer.setting("kid", "weekday_minutes"), 75)
        self.assertEqual(self._published(bridge, "weekday_minutes"), [])   # pending change kept
        self.assertEqual(self._published(bridge, "enabled"), ["ON"])       # missing one filled in
        self.assertEqual(self._published(bridge, "bonus")[0]["minutes"], 0)
        bridge.client.publish.reset_mock()
        bridge.publish_states()
        self.assertEqual(self._published(bridge, "enabled"), [])
        self.assertEqual(self._published(bridge, "bonus"), [])

    def test_pending_change_beats_changed_file(self, _):
        bridge, timer, path = self._bridge()
        self._set(bridge, "weekday_minutes", "45")
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:
            f.write(text.replace("weekday_minutes = 30", "weekday_minutes = 60"))
        timer.cfg = mt.Config(path)
        self.assertEqual(timer.setting("kid", "weekday_minutes"), 60)
        self._set(bridge, "weekday_minutes", "75")   # changed while the Mac slept
        bridge.publish_states()
        self.assertEqual(timer.setting("kid", "weekday_minutes"), 75)
        self.assertEqual(self._published(bridge, "weekday_minutes"), [])

    def test_invalid_and_deleted_values_are_replaced(self, _):
        bridge, timer, _ = self._bridge()
        bridge.publish_states()
        bridge.client.publish.reset_mock()
        with self.assertLogs("minertimer", level="WARNING"):
            self._set(bridge, "curfew", "99:99-07:00")
        bridge.publish_states()
        self.assertEqual(len(self._published(bridge, "curfew")), 1)
        self._set(bridge, "enabled", "")
        with self.assertLogs("minertimer", level="WARNING"):
            self._set(bridge, "bonus", "nonsense")
        bridge.publish_states()
        self.assertEqual(self._published(bridge, "enabled"), ["ON"])
        self.assertEqual(self._published(bridge, "bonus")[0]["minutes"], 0)


TODAY = dt.date(2026, 11, 3)


@mock.patch.object(pwd, "getpwnam", return_value=FAKE_PW)
class RetainedBonusTests(unittest.TestCase):
    _bridge = RetainedSettingsTests._bridge
    _published = RetainedSettingsTests._published

    def _start(self):
        bridge, timer, _ = self._bridge()
        self.day = TODAY
        timer.today = lambda: self.day
        return bridge, timer, timer.store

    def _bonus(self, bridge, msg_id, minutes, day=TODAY):
        bridge.on_message(bridge.base + "/kid/set/bonus",
                          json.dumps({"id": msg_id, "date": day.isoformat(), "minutes": minutes}))

    def _left(self, timer):
        st = timer.store.user("kid", timer.today())
        return max(0, timer.allowed("kid", st) / 60 - st["used"] / 60)

    def test_applied_once_even_after_restart(self, _):
        bridge, timer, store = self._start()
        self._bonus(bridge, "a", 30)
        self._bonus(bridge, "a", 30)
        self.assertEqual(timer.bonus_minutes("kid"), 30)
        timer.stop_now("kid")
        timer.store = mt.Store(store.state_dir)   # restart
        self._bonus(bridge, "a", 30)              # retained message delivered again
        self.assertTrue(timer.store.user("kid", TODAY)["stopped"])
        self.assertEqual(self._left(timer), 0)

    def test_bonus_after_stop_grants_exactly_the_difference(self, _):
        bridge, timer, _ = self._start()
        timer.store.user("kid", TODAY)["used"] = 600.0
        self._bonus(bridge, "a", 30)
        timer.stop_now("kid")
        self._bonus(bridge, "b", 20)              # less: stays blocked
        self.assertEqual(self._left(timer), 0)
        self._bonus(bridge, "c", 35)
        self.assertEqual(self._left(timer), 15)

    def test_other_day_is_ignored_and_replaced(self, _):
        bridge, timer, _ = self._start()
        self._bonus(bridge, "a", 30, TODAY - dt.timedelta(days=1))
        self._bonus(bridge, "b", 30, TODAY + dt.timedelta(days=9))
        bridge.publish_states()
        self.assertEqual(timer.bonus_minutes("kid"), 0)
        msg = self._published(bridge, "bonus")[-1]
        self.assertEqual((msg["date"], msg["minutes"]), (TODAY.isoformat(), 0))

    def test_clock_of_home_assistant_ahead_at_midnight(self, _):
        bridge, timer, _ = self._start()
        self._bonus(bridge, "a", 20, TODAY + dt.timedelta(days=1))
        bridge.publish_states()
        self.assertEqual(self._published(bridge, "bonus"), [])
        self.assertEqual(timer.bonus_minutes("kid"), 0)
        self.day = TODAY + dt.timedelta(days=1)
        bridge.publish_states()
        self.assertEqual(timer.bonus_minutes("kid"), 20)

    def test_button_and_midnight_update_the_broker(self, _):
        bridge, timer, _ = self._start()
        self._bonus(bridge, "a", 30)
        bridge.on_message(bridge.base + "/kid/set/add_bonus", "15")
        bridge.publish_states()
        msg = self._published(bridge, "bonus")[-1]
        self.assertEqual(msg["minutes"], 45)
        self._bonus(bridge, msg["id"], 45)        # our own message comes back
        self.assertEqual(timer.bonus_minutes("kid"), 45)
        self.day = TODAY + dt.timedelta(days=1)
        bridge.publish_states()
        msg = self._published(bridge, "bonus")[-1]
        self.assertEqual((msg["date"], msg["minutes"]), ("2026-11-04", 0))


try:
    import jinja2
except ImportError:
    jinja2 = None


@unittest.skipUnless(jinja2, "jinja2 is not installed")
@mock.patch.object(pwd, "getpwnam", return_value=FAKE_PW)
class HomeAssistantTemplateTests(unittest.TestCase):
    """The templates for Home Assistant calculate like minertimer."""

    def _render(self, name, now, ent, attrs):
        path = os.path.join(os.path.dirname(__file__), "..", "homeassistant", name)
        env = jinja2.Environment()

        def num(v, default=0):
            try:
                return float(v)
            except (TypeError, ValueError):
                return default
        env.filters["float"] = num
        env.filters["round"] = round

        def states(e):
            return next(v for k, v in ent.items() if e.endswith(k))
        with open(path, encoding="utf-8") as f:
            return float(env.from_string(f.read()).render(
                now=lambda: now, states=states, state_attr=lambda e, a: attrs.get(a)).strip())

    def test_same_result_as_minertimer(self, _):
        cases = 0
        for start in (dt.datetime(2026, 11, 3, 15, 0), dt.datetime(2026, 11, 7, 15, 0),
                      dt.datetime(2026, 11, 3, 19, 45, 30), dt.datetime(2026, 11, 3, 6, 0),
                      dt.datetime(2026, 11, 3, 23, 59, 30)):
            for curfew in ("", "20:00-07:00", "14:00-16:00"):
                for holiday in (False, True):
                    for used, stop, queued in ((0, False, 0), (10, False, 20), (90, False, 0), (95, False, 15),
                                               (10, True, 0), (10, True, 25)):
                        timer, s, clock, store, path = make(CONF, start=start)
                        day = start.date()
                        timer.today = lambda day=day: day
                        timer.clock = lambda start=start: start.timestamp()
                        timer.cfg.holidays = [(day, day)] if holiday else []
                        timer.set_override("kid", "curfew", curfew or "-")
                        st = store.user("kid", day)
                        st["used"] = used * 60.0
                        timer.apply_bonus("kid", "a", 5)
                        if stop:
                            timer.stop_now("kid")
                        timer.tick()
                        snap = dict(timer.snapshot["kid"])     # last state before sleep
                        total = 5 + queued
                        ent = {"data_from": snap["date"], "school_day": snap["weekday_minutes"],
                               "free_day": snap["weekend_minutes"], "bonus_today": total, "curfew": curfew}
                        shown = self._render("remaining.jinja", start, ent, snap)
                        timer.apply_bonus("kid", "b", total)   # the Mac wakes up
                        real = timer.remaining("kid", st) / 60
                        self.assertAlmostEqual(shown, real, delta=0.11,
                                               msg=str((start, curfew, holiday, used, stop, queued)))
                        cases += 1
        self.assertEqual(cases, 180)

    def test_new_day_starts_fresh_while_the_mac_sleeps(self, _):
        ent = {"data_from": "2026-11-06", "school_day": "30", "free_day": "60",
               "bonus_today": "0", "curfew": ""}
        attrs = {"used_min": 30.1, "forfeit_min": 5, "stopped": True, "bonus_minutes": 10, "holidays": []}
        sat = dt.datetime(2026, 11, 7, 0, 1)
        self.assertEqual(self._render("remaining.jinja", sat, ent, attrs), 60)
        self.assertEqual(self._render("played.jinja", sat, ent, attrs), 0)
        fri = dt.datetime(2026, 11, 6, 22, 0)
        self.assertEqual(self._render("played.jinja", fri, ent, attrs), 30.1)


class LanguageTests(unittest.TestCase):
    def test_detect_language(self):
        import plistlib
        d = tempfile.mkdtemp()
        de = os.path.join(d, "de.plist")
        en = os.path.join(d, "en.plist")
        with open(de, "wb") as f:
            plistlib.dump({"AppleLanguages": ["de-DE", "en-US"]}, f)
        with open(en, "wb") as f:
            plistlib.dump({"AppleLanguages": ["en-GB"]}, f)
        self.assertEqual(mt.detect_language(de), "de")
        self.assertEqual(mt.detect_language(en), "en")
        self.assertEqual(mt.detect_language(os.path.join(d, "missing.plist")), "en")

    def test_texts_complete(self):
        self.assertEqual(set(mt.STRINGS["de"]), set(mt.STRINGS["en"]))
        self.assertEqual(mt.Texts("de").minutes(1), "1 Minute")
        self.assertEqual(mt.Texts("en").minutes(5), "5 minutes")
        self.assertEqual(mt.Texts("fr").lang, "en")

    @mock.patch.object(pwd, "getpwnam", return_value=FAKE_PW)
    def test_english_messages(self, _):
        timer, s, clock, store, _ = make(CONF.replace("language = de", "language = en"))
        s.procs = [(500, 1000, FORGE)]
        timer.tick()
        self.assertIn("of play time left today", s.notes[0][2])
        run(timer, clock, 30 * 60 + 30)
        self.assertTrue(any("Minecraft ends in" in n[2] for n in s.notes))
        self.assertIn((500, signal.SIGTERM), s.killed)
        self.assertEqual(timer.snapshot["kid"]["status"], "blocked (limit)")
        self.assertEqual(timer.snapshot["kid"]["day_type"], "school day")


if __name__ == "__main__":
    unittest.main()
