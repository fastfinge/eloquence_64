"""Pure Eloquence Text Builder and Engine Encoding selection."""

from dataclasses import dataclass
from enum import Enum
import re
from types import MappingProxyType

from . import _text_preprocessing


pause_re = re.compile(r"([a-zA-Z0-9]|\s)([,.:;?!)])(\2*?)(\s|[\\/]|$|$)")
time_re = re.compile(r"(\d):(\d+):(\d+)")
punctuation = b",.?:;)(?!"
# Closing brackets openevv names when anything at all separates them from the
# text on their left.  See _insert_pause_commands() and attach_spaced_brackets().
_CLOSING_BRACKETS = ")]}"

_ENGINE_ENCODINGS = MappingProxyType(
	{
		393216: "gb18030",
		524288: "cp932",
		655360: "cp949",
	}
)

_BREAK_FACTORS = MappingProxyType(
	{
		10: 1,
		43: 2,
		60: 3,
		75: 4,
		85: 5,
	}
)


# The backquote codes a pronunciation dictionary value may carry, as Eloquence
# Dictionary Manager's validator defines them: a phonetic string, an emphasis
# code, or a spelling-mode code.  _keep_dictionary_codes() checks where each may sit.
# Whitespace means ASCII whitespace: the engines ignore a code after a no-break
# space, which str.isspace() and a Unicode \s would accept.
_DICTIONARY_CODE = re.compile(
	r"`(?:(?P<spr>\[)|(?P<emphasis>00|[0-4])(?=\s)|ts(?P<spelling>[0-3])(?!\d))", re.ASCII
)
_ASCII_WHITESPACE = frozenset(" \t\n\r\v\f")
_ASCII_DIGITS = frozenset("0123456789")
# What a phonetic string may hold to reach the engine untouched.  All 217,354 in
# the community's, Alt's and openevv's sets are closed and use only letters,
# digits and ' . : ? @ ~.  No whitespace: the engine then reads the string as
# text, crash words included, and `[.1kwi caesure] kills the proprietary engine.
# No non-ASCII: encoding could turn a lookalike into a live backquote.  No slash
# or backslash, since the Pause Policy acts on a mark before one, and no
# backquote.  Not empty, as Eloquence Dictionary Manager requires.  Any other
# phonetic string is treated as text.  The time fix, which would put a space
# into "1:2:3", runs only on the text between codes.
_PHONETIC_BODY = re.compile(r"[!-.0-\[\^-_a-~]+")
# Spelling mode outlives the utterance that turned it on, on the proprietary
# engine and openevv alike.  See build().
SPELLING_RESET = "`ts0 "


class Backquotes(Enum):
	"""What the Eloquence Text Builder does with a backquote in spoken text."""

	SPACES = "spaces"
	"""Every backquote becomes a space: backquote voice tags are off."""
	COMMANDS = "commands"
	"""Every backquote reaches the engine: backquote voice tags are on."""
	DICTIONARY_CODES = "dictionaryCodes"
	"""Only the codes a dictionary value may carry reach the engine."""


@dataclass(frozen=True)
class BuildOptions:
	"""Settings snapshotted for one Eloquence Text Builder invocation."""

	volume: int
	rate: int
	pause_mode: int
	backquotes: Backquotes
	abbreviation_dict: bool
	phrase_prediction: bool
	# Set only for the in-process openevv backend, which speaks the *name* of a
	# bracket that anything separates from its text.  Guards two rewrites: the
	# whitespace one in attach_spaced_brackets(), and the Pause Policy's command
	# placement in _insert_pause_commands().
	openevv_bracket_fixes: bool = False


def _insert_pause_commands(text: str, command: str, protect_closing_brackets: bool) -> str:
	"""Place a Pause Policy command before each punctuation mark.

	``protect_closing_brackets`` skips a closing bracket that is up against the
	text on its left, because inserting the command there would separate the two
	and openevv then speaks the bracket's name -- the very thing
	attach_spaced_brackets() has just finished preventing.  Measured at 11025 Hz
	against the proprietary engine, which is unaffected either way: "paren)" is
	1.00x, "paren `p0)" is 1.51x and "paren )" is also 1.51x, all three being
	23144 samples on the proprietary engine.

	Only closing brackets need this.  An opening bracket is unaffected by a
	preceding command (" `p0(letter" measures 1.00x), and nothing in the pipeline
	puts one there today in any case -- but the check is written against a set of
	brackets rather than ")" alone so that adding one to pause_re cannot
	reintroduce this quietly.

	A bracket that whitespace still separates from its text keeps its command: it
	is standing alone, as in character navigation, and being announced is then
	correct rather than a defect.
	"""

	def replace(match):
		prefix, mark, repeats, suffix = match.groups()
		if protect_closing_brackets and mark in _CLOSING_BRACKETS and not prefix.isspace():
			return match.group(0)
		return f"{prefix} {command}{mark}{repeats}{suffix}"

	return pause_re.sub(replace, text)


def _keep_dictionary_codes(text: str) -> str:
	"""Turn every backquote a dictionary value may not carry into a space.

	Eloquence Dictionary Manager's validation rule, applied backquote by
	backquote instead of rejecting the text: a phonetic string (`[...]) or an
	emphasis code (`0 to `4, or `00, followed by whitespace) must start the text
	or follow whitespace.  `ts1 to `ts3 may sit anywhere.  `ts0 must start the
	text or follow whitespace, because the engines ignore one glued to the word
	before it.  Text that leaves spelling on gets a `ts0 at its end.
	"""

	kept = []
	spelling_on = False
	start = 0
	position = text.find("`")
	while position >= 0:
		match = _DICTIONARY_CODE.match(text, position)
		after_space = position == 0 or text[position - 1] in _ASCII_WHITESPACE
		turns_spelling_on = match is not None and match["spelling"] not in (None, "0")
		if match is not None and (after_space or turns_spelling_on):
			if match["spelling"] is not None:
				spelling_on = turns_spelling_on
		else:
			kept.append(text[start:position])
			kept.append(" ")
			start = position + 1
		position = text.find("`", position + 1)
	kept.append(text[start:])
	if spelling_on:
		kept.append(" `ts0")
	return "".join(kept)


def _preprocess_dictionary_value(text: str, voice_id) -> str:
	"""Keep a dictionary value's allowed codes, and preprocess only the text between them.

	The engine expands a dictionary entry without any of this driver's text
	fixes, so a phonetic string must reach it untouched: the English rewrite of
	"word.word" to "word dot word" would turn `[.1kwi.nwa] into a string the
	engines spell out.  Only a closed one that _PHONETIC_BODY allows does; any
	other is preprocessed with the text around it, crash fixes included.  The
	rule is decided on the value as given, as Eloquence Dictionary Manager
	decides it, and a backquote that preprocessing produces from a lookalike
	such as a fullwidth grave accent becomes a space.
	"""

	text = _keep_dictionary_codes(text)
	pieces = []
	start = 0
	after_spelling_code = False
	position = text.find("`")
	while position >= 0:
		# Every backquote left is a code _keep_dictionary_codes() kept.
		match = _DICTIONARY_CODE.match(text, position)
		end = match.end()
		if match["spr"] is not None:
			close = text.find("]", position)
			if close < 0 or not _PHONETIC_BODY.fullmatch(text, position + 2, close):
				# Left in the text around it, where its backquote becomes a space.
				position = text.find("`", position + 1)
				continue
			end = close + 1
		pieces.append(
			_preprocess_between(text[start:position], voice_id, start > 0, True, after_spelling_code)
		)
		pieces.append(text[position:end])
		after_spelling_code = match["spelling"] is not None
		start = end
		position = text.find("`", end)
	pieces.append(_preprocess_between(text[start:], voice_id, start > 0, False, after_spelling_code))
	return "".join(pieces)


def _preprocess_between(
	text: str, voice_id, after_code: bool, before_code: bool, after_spelling_code: bool = False
) -> str:
	"""Preprocess the text between two kept codes without letting it see them.

	A backquote stands in for each neighbouring code while preprocessing runs,
	so a rule that looks one character past the text, such as the French fix
	for "quil" before a non-letter, sees what it would see in the whole value.
	Every backquote left afterwards becomes a space, and the time fix runs here
	rather than over the phonetic strings.  Preprocessing can turn a lookalike
	such as a fullwidth １ into a digit, which after a spelling code would make
	`ts0 into `ts01, a code the engines do not read, so a space goes between.
	"""

	left = "`" if after_code else ""
	right = "`" if before_code else ""
	done = _text_preprocessing.preprocess(left + text + right, voice_id)
	if left and done.startswith(left):
		done = done[len(left) :]
	if right and done.endswith(right):
		done = done[: -len(right)]
	done = time_re.sub(r"\1:\2 \3", done.replace("`", " "))
	if after_spelling_code and done[:1] in _ASCII_DIGITS:
		done = " " + done
	return done


def _engine_encode(text: str, voice_id) -> bytes:
	encoding = _ENGINE_ENCODINGS.get(voice_id)
	if encoding is not None:
		return text.encode(encoding, errors="replace")
	code_page = _text_preprocessing.code_page_for(voice_id)
	text_bytes = _text_preprocessing._wchar_to_mbcs(text, code_page)
	if text_bytes is None:
		text_bytes = text.encode(f"cp{code_page}" if code_page else "mbcs", errors="replace")
	return text_bytes


def build(
	text: str,
	voice_id: int,
	options: BuildOptions,
	opens_utterance: bool = True,
	first_on_engine: bool = True,
) -> bytes:
	"""Build engine-ready Eloquence Text bytes for a Voice ID.

	Only the fragment that opens an utterance sets the volume inline.  openevv
	follows IBM's 4.3 and ends the stretch of text at any voice change, `vv to
	the volume it already has included, so a `vv opening every fragment put a
	pause and a fresh intonation wherever NVDA split a sentence -- at every line
	break in Say All.  ETI's 6.1 does not.  The volume is the engine's already,
	through eciSetVoiceParam, so later fragments lose nothing by going without.
	See tests/test_openevv_phrasing.py.

	A fragment turns spelling mode off before its text.  A dictionary value that
	turns it on and never off would otherwise have every later utterance
	spelled, until the engine restarts.  Unlike `vv, `ts0 does not end openevv's
	phrase: a sentence split across two fragments sounds the same with and
	without one in front of the second.  With backquote voice tags off every
	fragment does it, since spoken text cannot turn spelling on.  With them on,
	only the first fragment each engine speaks in an utterance (*first_on_engine*)
	does, so spelling the author turned on carries across a line break as
	before.  Per engine rather than per utterance, because an utterance can
	cross backends mid-sentence and each engine keeps its own spelling mode.
	"""

	try:
		voice_id = int(voice_id)
	except (TypeError, ValueError):
		pass
	if options.backquotes is Backquotes.DICTIONARY_CODES:
		text = _preprocess_dictionary_value(text, voice_id)
	else:
		text = _text_preprocessing.preprocess(text, voice_id)
	# Before any backquote command is added, so the rewrite only ever sees user
	# text.  Skipped whenever backquotes reach the engine: with voice tags on the
	# author is addressing the engine directly and spacing may be deliberate, and
	# a dictionary value is previewed as the engine would expand the entry.
	if options.openevv_bracket_fixes and options.backquotes is Backquotes.SPACES:
		text = _text_preprocessing.attach_spaced_brackets(text)
	if options.backquotes is Backquotes.SPACES:
		text = text.replace("`", " ")
	# The Pause Policy reads the character before each mark, and this prefix is
	# what gives a fragment opening on a mark a space there.  So it stays on
	# until the policy has run, whichever fragment this is, and only then goes.
	volume = f"`vv{options.volume} "
	text = volume + text
	if options.pause_mode == 0:
		text = _insert_pause_commands(text, "`p0", options.openevv_bracket_fixes)
	elif options.pause_mode == 2:
		text = _insert_pause_commands(text, "`p1", options.openevv_bracket_fixes)
	if not opens_utterance:
		text = text[len(volume) :]
	if first_on_engine or options.backquotes is not Backquotes.COMMANDS:
		text = SPELLING_RESET + text
	if options.backquotes is not Backquotes.DICTIONARY_CODES:
		# _preprocess_between() has done it, keeping it out of phonetic strings.
		text = time_re.sub(r"\1:\2 \3", text)
	text = f"`da{int(options.abbreviation_dict)} {text}"
	text = f"`pp{int(options.phrase_prediction)} {text}"
	return _engine_encode(text, voice_id)


def break_fragment(time_ms: int, options: BuildOptions) -> bytes:
	"""Build an engine-ready break fragment for the snapshotted speech rate."""

	keys = sorted(_BREAK_FACTORS.keys())
	if options.rate <= keys[0]:
		factor = _BREAK_FACTORS[keys[0]]
	elif options.rate >= keys[-1]:
		factor = _BREAK_FACTORS[keys[-1]]
	else:
		# Interpolation lands exactly on the table value when the rate is a key.
		left_index = [index for index, rate in enumerate(keys) if rate < options.rate][-1]
		right_index = left_index + 1
		left_rate = keys[left_index]
		right_rate = keys[right_index]
		factor = 1.0 * _BREAK_FACTORS[left_rate] + (
			_BREAK_FACTORS[right_rate] - _BREAK_FACTORS[left_rate]
		) * (options.rate - left_rate) / (right_rate - left_rate)
	pause_factor = int(factor * time_ms)
	return f"`p{pause_factor}.".encode("ascii")


def trailing_pause(last_built: bytes, options: BuildOptions) -> "bytes | None":
	"""Build the ending fragment required by the active Pause Policy.

	It opens with a space because ReLoq C joins one eciAddText to the next with
	nothing between them: without it, a last word "zqkey" was read as
	"zqkey`p0", so no dictionary entry applied to it, and a phonetic string
	there ran 6.1 s instead of 0.95 s.  NVDA's speech.speak() already ends
	every string with spaces, so this matters for text a caller hands the
	driver directly, such as previewEciPronunciation().  The proprietary engine
	and openevv treat the call boundary as a separator, and are byte-identical
	either way.
	"""

	trimmed = last_built.rstrip()
	if trimmed and trimmed[-1] in punctuation:
		return None
	pause_value = 0 if options.pause_mode == 0 else 1
	return f" `p{pause_value} ".encode("ascii")
