"""The Synth Driver against the *real* _eloquence module.

Every other driver test substitutes a fake `_eloquence`, which is fast and
focused but cannot catch the driver calling something the real module does not
have.  Exactly that shipped once: `speak()` read `_eloquence._client._sequence`
after the Speech Generation counter had moved to the shared Audio Playback
Pipeline, and the fake happened to define the old private attribute, so 141
tests passed while NVDA died with

	AttributeError: 'EloquenceHostClient' object has no attribute '_sequence'

on the first utterance.  These tests wire the real module to the real driver with
only NVDA itself stubbed, so a mismatch fails here instead of at run time.
"""

import builtins
import importlib
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).parents[1]


class _FakePlayer:
	def __init__(self, *args, **kwargs):
		pass

	def feed(self, data, onDone=None):
		if onDone:
			onDone()

	def sync(self):
		pass

	def idle(self):
		pass

	def stop(self):
		pass

	def pause(self, switch):
		pass

	def close(self):
		pass


class _Notification:
	def __init__(self):
		self.calls = []

	def notify(self, **kwargs):
		self.calls.append(kwargs)


class _SynthBase:
	"""Stands in for NVDA's SynthDriver base, as tests/test_language_scope.py does."""

	@staticmethod
	def VoiceSetting():
		return object()

	@staticmethod
	def VariantSetting():
		return object()

	@staticmethod
	def RateSetting():
		return object()

	@staticmethod
	def PitchSetting():
		return object()

	@staticmethod
	def InflectionSetting():
		return object()

	@staticmethod
	def VolumeSetting():
		return object()

	def __init__(self, *args, **kwargs):
		pass

	def _percentToParam(self, value, min_value, max_value):
		return int(min_value + (max_value - min_value) * value / 100)

	def _paramToPercent(self, value, min_value, max_value):
		return int((value - min_value) * 100 / (max_value - min_value))

	def initSettings(self):
		pass


def _install_nvda_stubs():
	config_module = types.ModuleType("config")
	config_module.conf = {
		"audio": {"outputDevice": "default"},
		"speech": {"outputDevice": "default", "eci": {}},
		"eloquence": {},
	}
	nvwave_module = types.ModuleType("nvwave")
	nvwave_module.WavePlayer = _FakePlayer
	build_version_module = types.ModuleType("buildVersion")
	build_version_module.version_year = 2026

	speech_commands = types.ModuleType("speech.commands")

	class _Command:
		def __init__(self, *args, **kwargs):
			for key, value in kwargs.items():
				setattr(self, key, value)

	class IndexCommand(_Command):
		def __init__(self, index):
			self.index = index

	class LangChangeCommand(_Command):
		def __init__(self, lang):
			self.lang = lang

	class BreakCommand(_Command):
		def __init__(self, time):
			self.time = time

	class CharacterModeCommand(_Command):
		def __init__(self, state):
			self.state = state

	class _Prosody(_Command):
		def __init__(self, multiplier=1, offset=0):
			self._multiplier = multiplier
			self._offset = offset
			self.multiplier = multiplier
			self.offset = offset

	class PitchCommand(_Prosody):
		pass

	class RateCommand(_Prosody):
		pass

	class VolumeCommand(_Prosody):
		pass

	class PhonemeCommand(_Command):
		def __init__(self, ipa, text=None):
			self.ipa = ipa
			self.text = text

	for module in (speech_commands,):
		module.IndexCommand = IndexCommand
		module.LangChangeCommand = LangChangeCommand
		module.BreakCommand = BreakCommand
		module.CharacterModeCommand = CharacterModeCommand
		module.PitchCommand = PitchCommand
		module.RateCommand = RateCommand
		module.VolumeCommand = VolumeCommand
		module.PhonemeCommand = PhonemeCommand

	speech_module = types.ModuleType("speech")
	speech_module.commands = speech_commands

	synth_driver_handler = types.ModuleType("synthDriverHandler")
	synth_driver_handler.SynthDriver = _SynthBase
	synth_driver_handler.synthIndexReached = _Notification()
	synth_driver_handler.synthDoneSpeaking = _Notification()
	synth_driver_handler.VoiceInfo = lambda *args, **kwargs: types.SimpleNamespace(
		id=args[0] if args else None, displayName=args[1] if len(args) > 1 else None
	)

	gui_module = types.ModuleType("gui")
	gui_module.settingsDialogs = types.SimpleNamespace(SettingsPanel=object)
	gui_module.guiHelper = types.SimpleNamespace()
	gui_module.messageBox = lambda *args, **kwargs: None

	driver_handler = types.ModuleType("driverHandler")
	driver_handler.NumericDriverSetting = lambda *args, **kwargs: object()
	driver_handler.BooleanDriverSetting = lambda *args, **kwargs: object()
	driver_handler.DriverSetting = lambda *args, **kwargs: object()

	addon_handler = types.ModuleType("addonHandler")
	addon_handler.initTranslation = lambda: None
	# NVDA's initTranslation() installs the gettext marker into builtins; the
	# driver uses _() at class-body time, so it has to exist before import.
	if not hasattr(builtins, "_"):
		builtins._ = lambda text: text

	stubs = {
		"config": config_module,
		"nvwave": nvwave_module,
		"buildVersion": build_version_module,
		"speech": speech_module,
		"speech.commands": speech_commands,
		"synthDriverHandler": synth_driver_handler,
		"gui": gui_module,
		"wx": types.ModuleType("wx"),
		"winsound": types.ModuleType("winsound"),
		"core": types.SimpleNamespace(postNvdaStartup=types.SimpleNamespace(register=lambda f: None)),
		"globalVars": types.SimpleNamespace(appArgs=types.SimpleNamespace(secure=False)),
		"driverHandler": driver_handler,
		"addonHandler": addon_handler,
		"logHandler": types.ModuleType("logHandler"),
	}
	previous = {name: sys.modules.get(name) for name in stubs}
	sys.modules.update(stubs)
	return previous, config_module


POLISH = str(0x110000)
GREEK = str(0x120000)
ARAGONESE = str(0x130000)


class _RecordingBackend:
	"""Accepts Host Commands without an engine behind them."""

	def __init__(self, pipeline):
		self.pipeline = pipeline
		self.commands = []
		self.started = True

	def ensure_started(self):
		self.started = True

	def send_command(self, command, wait=True, **payload):
		self.commands.append((command, payload))
		return {"params": {}, "voiceParams": {}}

	def stop(self):
		self.pipeline.cancel()

	def shutdown(self):
		self.started = False


class DriverAgainstRealModuleTests(unittest.TestCase):
	def setUp(self):
		self._previous, self._config = _install_nvda_stubs()
		self.addCleanup(self._restore)
		for name in list(sys.modules):
			if name.startswith("addon.synthDrivers"):
				del sys.modules[name]
		self.eloquence = importlib.import_module("addon.synthDrivers._eloquence")
		self.driver_module = importlib.import_module("addon.synthDrivers.eloquence")
		# Real module, real driver, fake transport: the engine is what we do not
		# want here, not the wiring between the two Python modules.
		self.backend = _RecordingBackend(self.eloquence._pipeline)
		self.eloquence._client = self.backend
		self.eloquence._active = self.backend
		self.eloquence._direct_client = None
		self.eloquence.voice_params.update({1: 50, 2: 65, 3: 30, 4: 0, 5: 0, 6: 50, 7: 92})
		# Keep the synthesis worker from draining synth_queue, so the tests can
		# inspect exactly what speak() queued.  The worker itself is covered by
		# tests/test_backend_routing.py.
		self.eloquence.process = lambda: None

	def _restore(self):
		for name, module in self._previous.items():
			if module is None:
				sys.modules.pop(name, None)
			else:
				sys.modules[name] = module
		for name in list(sys.modules):
			if name.startswith("addon.synthDrivers"):
				del sys.modules[name]

	def _new_driver(self):
		driver = self.driver_module.SynthDriver.__new__(self.driver_module.SynthDriver)
		driver._pause_mode = 1
		driver._backquoteVoiceTags = False
		driver._ABRDICT = False
		driver._phrasePrediction = False
		driver._defaultVoice = "65536"
		driver.curvoice = "65536"
		driver._lastEngineVoice = "65536"
		driver._languageOverrideActive = False
		driver._variant = "1"
		driver.rate = 50
		return driver

	def test_speak_uses_only_public_module_api(self):
		# The regression this file exists for: speak() reached into
		# _eloquence._client._sequence, which stopped existing.
		driver = self._new_driver()
		driver.speak(["hello world"])
		queued = []
		while not self.eloquence.synth_queue.empty():
			queued.append(self.eloquence.synth_queue.get_nowait())
		self.assertEqual(len(queued), 1)
		_outlist, seq = queued[0]
		self.assertEqual(seq, self.eloquence.current_generation())

	def test_speak_with_an_index_and_a_language_change_does_not_raise(self):
		driver = self._new_driver()
		commands = self.driver_module
		driver.speak(
			[
				commands.LangChangeCommand("en-US"),
				"english",
				commands.IndexCommand(7),
				commands.LangChangeCommand("de-DE"),
				"deutsch",
				commands.BreakCommand(100),
			]
		)
		self.assertFalse(self.eloquence.synth_queue.empty())

	def test_the_queued_operations_are_all_callable_module_attributes(self):
		# Each queued entry is (callable, args) executed later on the synthesis
		# worker.  A stale reference here would fail only at speech time.
		driver = self._new_driver()
		driver.speak(["hello", self.driver_module.IndexCommand(1)])
		outlist, _seq = self.eloquence.synth_queue.get_nowait()
		for func, args in outlist:
			with self.subTest(func=getattr(func, "__name__", func)):
				self.assertTrue(callable(func))
				self.assertIsInstance(args, tuple)

	def test_running_the_queued_operations_reaches_the_backend(self):
		# Actually execute what speak() queued, which is what the synthesis
		# worker does, so a bad call signature cannot hide behind a lambda.
		driver = self._new_driver()
		driver.speak(["hello world"])
		outlist, _seq = self.eloquence.synth_queue.get_nowait()
		for func, args in outlist:
			func(*args)
		self.assertIn("addText", [command for command, _payload in self.backend.commands])
		self.assertIn("synthesize", [command for command, _payload in self.backend.commands])

	def test_only_the_first_text_fragment_sets_the_volume(self):
		# Say All puts an index at every line break, so a sentence that wraps is
		# two fragments.  openevv ends the phrase at an inline `vv -- a pause
		# and a fresh intonation in the middle of the sentence -- where 6.1 does
		# not, and the volume is already the engine's through eciSetVoiceParam.
		driver = self._new_driver()
		commands = self.driver_module
		driver.speak(
			[
				"The committee reviewed the proposal and",
				commands.IndexCommand(1),
				"decided to approve it",
				commands.LangChangeCommand("de-DE"),
				"und dann",
				commands.BreakCommand(100),
				"weiter.",
			]
		)
		outlist, _seq = self.eloquence.synth_queue.get_nowait()
		texts = [args[0] for func, args in outlist if func is self.eloquence.speak]
		# Every built fragment opens with `pp; breaks and the trailing pause are
		# bare `p commands.
		with_text = [text for text in texts if text.startswith(b"`pp")]
		self.assertEqual(len(with_text), 4)
		self.assertIn(b"`vv", with_text[0])
		for text in with_text[1:]:
			with self.subTest(text=text):
				self.assertNotIn(b"`vv", text)

	def _texts_sent(self):
		outlist, _seq = self.eloquence.synth_queue.get_nowait()
		for func, args in outlist:
			func(*args)
		return [payload["text"] for command, payload in self.backend.commands if command == "addText"]

	def test_preview_honours_dictionary_codes_with_voice_tags_off(self):
		# Eloquence Dictionary Manager's Play new: a phonetic string must reach
		# the engine, where speak() would turn its backquote into a space.
		driver = self._new_driver()
		driver.previewEciPronunciation("`[.1Ar.0min] `vv10 loud")
		self.assertEqual(
			self._texts_sent(),
			[b"`pp0 `da0 `ts0 `vv92 `[.1Ar.0min]  vv10 loud", b" `p1 "],
		)
		self.assertFalse(driver._backquoteVoiceTags)

	def test_preview_keeps_only_dictionary_codes_with_voice_tags_on(self):
		driver = self._new_driver()
		driver._backquoteVoiceTags = True
		driver.previewEciPronunciation("`[.1Ar.0min] `vv10 loud")
		self.assertEqual(
			self._texts_sent(),
			[b"`pp0 `da0 `ts0 `vv92 `[.1Ar.0min]  vv10 loud", b" `p1 "],
		)
		self.assertTrue(driver._backquoteVoiceTags)

	def test_spelling_an_author_turns_on_carries_across_an_index_with_voice_tags_on(self):
		driver = self._new_driver()
		driver._backquoteVoiceTags = True
		driver.speak(["`ts1 alpha", self.driver_module.IndexCommand(1), "bravo `ts0."])
		self.assertEqual(
			self._texts_sent(),
			[b"`pp0 `da0 `ts0 `vv92 `ts1 alpha", b"`pp0 `da0 bravo `ts0."],
		)

	def test_cancelling_advances_the_generation_the_driver_reads(self):
		before = self.eloquence.current_generation()
		self.eloquence.stop()
		self.assertGreater(self.eloquence.current_generation(), before)

	def test_a_direct_only_voice_is_listed_only_when_the_engine_reports_it(self):
		driver = self._new_driver()
		for voice in (POLISH, GREEK, ARAGONESE):
			self.assertNotIn(voice, driver._getAvailableVoices())

		# What ReLoq C reports, and then what openevv does.
		self.eloquence._direct_languages = frozenset({65536, int(GREEK), int(ARAGONESE)})
		voices = driver._getAvailableVoices()
		self.assertEqual(voices[GREEK].displayName, "Greek")
		self.assertEqual(voices[ARAGONESE].displayName, "Aragonese")
		self.assertNotIn(POLISH, voices)

		self.eloquence._direct_languages = frozenset({65536, int(POLISH)})
		voices = driver._getAvailableVoices()
		self.assertEqual(voices[POLISH].displayName, "Polish")
		self.assertNotIn(GREEK, voices)

	def test_a_language_reported_without_a_name_here_is_not_listed(self):
		# ReLoq C reports traditional Chinese, which has no entry in the table.
		driver = self._new_driver()
		before = set(driver._getAvailableVoices())
		self.eloquence._direct_languages = frozenset({65536, 0x60001})
		self.assertEqual(set(driver._getAvailableVoices()), before)

	def test_greek_text_switches_to_greek_only_when_the_engine_has_it(self):
		driver = self._new_driver()
		for tag in ("el", "el-GR", "el_GR"):
			with self.subTest(tag=tag):
				self.assertIsNone(driver._resolve_voice_for_language(tag))
		self.eloquence._direct_languages = frozenset({65536, int(GREEK), int(ARAGONESE)})
		for tag in ("el", "el-GR", "el_GR"):
			with self.subTest(tag=tag):
				self.assertEqual(driver._resolve_voice_for_language(tag), GREEK)
		self.assertEqual(driver._resolve_voice_for_language("an"), ARAGONESE)
		self.assertIsNone(driver._resolve_voice_for_language("pl"))
		# Aragonese is not a kind of Spanish, and Spanish is still Spanish.
		self.assertEqual(driver._resolve_voice_for_language("es-ES"), "131072")

	def test_a_saved_voice_this_engine_lacks_falls_back_to_american_english(self):
		# Greek chosen under ReLoq C, then the engine changed.
		driver = self._new_driver()
		driver._set_voice(GREEK)
		self.assertEqual(driver._get_voice(), "65536")
		self.assertIn(("setParam", {"paramId": 9, "value": 65536}), self.backend.commands)
		self.assertNotIn(("setParam", {"paramId": 9, "value": int(GREEK)}), self.backend.commands)

	def test_a_voice_the_engine_has_is_selected(self):
		driver = self._new_driver()
		self.eloquence._direct_languages = frozenset({65536, int(GREEK)})
		driver._set_voice(GREEK)
		self.assertEqual(driver._get_voice(), GREEK)
		self.assertIn(("setParam", {"paramId": 9, "value": int(GREEK)}), self.backend.commands)

	def test_the_reloq_c_timing_setting_is_offered_only_with_reloq_c(self):
		# It means nothing to the other engines, whose users would otherwise be
		# shown a control that does nothing.
		driver = self._new_driver()

		(clock,) = driver._reloqSettings

		self.eloquence._direct_engine = None
		self.assertNotIn(clock, driver._get_supportedSettings())
		self.eloquence._direct_engine = self.eloquence.OPENEVV
		self.assertEqual(driver._get_supportedSettings(), driver._commonSettings)
		self.eloquence._direct_engine = self.eloquence.RELOQ
		self.assertEqual(driver._get_supportedSettings(), driver._commonSettings + (clock,))

	def test_the_reloq_c_timing_choices_are_the_clocks_the_engine_has(self):
		driver = self._new_driver()
		choices = driver._get_availableAcousticclocks()
		self.assertEqual(set(choices), set(self.eloquence.ACOUSTIC_CLOCKS))
		# NVDA lists them in this order, so the default comes first.
		self.assertEqual(next(iter(choices)), self.eloquence.DEFAULT_ACOUSTIC_CLOCK)
		self.assertEqual(driver._get_acousticClock(), self.eloquence.DEFAULT_ACOUSTIC_CLOCK)
		driver._set_acousticClock("fine")
		self.assertEqual(driver._get_acousticClock(), "fine")

	def test_pause_reaches_the_shared_pipeline(self):
		self.eloquence._pipeline.player = _FakePlayer()
		self.eloquence.pause(True)  # must not raise

	def _construct(self, calls, **failing):
		"""Run the real SynthDriver.__init__ with the engine start and the dictionary steps recorded."""
		runtime = self.driver_module._dictionary_runtime

		def step(name):
			def record(*args):
				calls.append(name)
				if name in failing:
					raise failing[name]

			return record

		with (
			mock.patch.object(runtime, "prepare", step("prepare")),
			mock.patch.object(self.eloquence, "initialize", step("initialize")),
			mock.patch.object(runtime, "start_watching", step("watch")),
		):
			return self.driver_module.SynthDriver()

	def test_dictionaries_are_made_current_before_the_engine_starts_and_watched_after(self):
		calls = []
		self._construct(calls)
		self.assertEqual(calls, ["prepare", "initialize", "watch"])

	def test_a_watcher_that_cannot_start_does_not_stop_the_synth_loading(self):
		calls = []
		with self.assertLogs(self.driver_module.log, "ERROR"):
			driver = self._construct(calls, watch=RuntimeError("no threads today"))
		self.assertEqual(calls, ["prepare", "initialize", "watch"])
		self.assertIsNotNone(driver)

	def test_the_watcher_is_not_started_when_the_engine_fails_to_start(self):
		calls = []
		with self.assertLogs(self.driver_module.log, "ERROR"), self.assertRaises(OSError):
			self._construct(calls, initialize=OSError("no engine"))
		self.assertEqual(calls, ["prepare", "initialize"])

	def test_terminating_stops_the_watcher_first(self):
		driver = self._construct([])
		calls = []
		runtime = self.driver_module._dictionary_runtime
		with (
			mock.patch.object(runtime, "stop_watching", lambda: calls.append("stop watching")),
			mock.patch.object(self.eloquence, "close_audio", lambda: calls.append("close audio")),
			mock.patch.object(self.eloquence, "terminate", lambda: calls.append("terminate")),
			# NVDA's base class has a terminate() of its own, which the stand-in lacks.
			mock.patch.object(_SynthBase, "terminate", lambda self: None, create=True),
		):
			driver.terminate()
		self.assertEqual(calls, ["stop watching", "close audio", "terminate"])

	def test_the_engine_is_started_on_the_generated_dictionary_folder(self):
		# initialize() needs a real engine, so check what it is written to pass.
		source = Path(self.eloquence.__file__).read_text(encoding="utf-8")
		self.assertIn('"dataDirectory": _dictionary_runtime.active_directory()', source)
		self.assertNotIn('"dataDirectory": os.path.join(os.path.dirname(eci_path))', source)


if __name__ == "__main__":
	unittest.main()
