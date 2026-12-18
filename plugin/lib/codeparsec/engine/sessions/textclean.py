"""Text preparation shared by the index and the search: what counts as noise, and how words are compared.

Phase 0 showed that two kinds of noise dominate the hits unless they are removed before indexing:
attachment boilerplate with the paths of pasted images, and the directory parts of paths.
"""
from __future__ import annotations

import re
import unicodedata

# German and English words that say nothing about a topic. Stored folded (lower case, no diacritics).
STOP = frozenset("""
der die das und oder ist sind ein eine einen einem einer eines mit von fuer fur auf den dem des nicht auch wie was wir ich du es im in zu
bitte mach mal noch dann wenn soll kann aber als also am an aus bei bin bis da dass damit dort durch er sie ihr ihm ihn ihre
euch uns unser mein meine dein deine sein seine kein keine keinen hat habe haben hatte hatten wird werden wurde wurden worden war waren
waere ware sei seid man mehr nur schon sehr so ueber uber um unter vom vor zum zur zwischen jetzt hier doch denn weil ob nach nun
oben unten immer wieder ja nein nee okay gut danke gerne dies diese dieser dieses diesen diesem jede jeder jedes alle alles allem allen
etwas nichts viel viele wenig ganz gar genau einfach eigentlich vielleicht irgendwie halt eben mir mich dir dich sich wo wann warum wieso
weshalb welche welcher welches wer wem wen muss musst muessen mussen sollte sollten koennte konnte konnen koennen kannst willst will wollen
moechte mochte machen macht gemacht mache geht gehen gibt geben kommt kommen sehen sieht siehe schau lass lasst tun tut dabei dazu davon
dafuer dafur daran darauf darin dadurch deshalb trotzdem sonst bzw etc usw ggf zb erst erstmal direkt gleich bereits beim ins ans aufs
ohne gegen waehrend wahrend sowie sodass somit jedoch zwar hin her neu neue neuen neuer neues andere anderen anderer anderes beide
the and for with that this are was you can not have from but a an of to is it on at by be as or if we i me my our your its they them their
there here then than so do does did done has had will would should could may might must shall been being were what which who whom whose
when where why how all any both each few more most other some such no nor only own same too very just also into out up down over under
again further once about above after before between through during against these those am he she his her him us let lets get got make
made use used using need needs want wants like please thanks thank yes yeah ok now still already one two new see look try
""".split())

# Blocks that Claude Code or the IDE put into a user message; they are not the user's words.
_TAG_BLOCKS = re.compile(
    r"<(system-reminder|ide_opened_file|ide_selection|ide_diagnostics|local-command-stdout|local-command-stderr|"
    r"local-command-caveat)>.*?</\1>", re.S)

# A user text that starts like this is a wrapper (slash command, task notice, hook output), not a prompt.
_JUNK_STARTS = (
    "<system-reminder>", "<local-command", "<command-name>", "<command-message>", "<command-args>", "<task-notification>",
    "[Request interrupted", "This session is being continued", "[System]", "Caveat: The messages below",
    "<bash-input>", "<bash-stdout>", "<bash-stderr>", "<user-prompt-submit-hook>",
)

_IMAGE_EXTENSIONS = ("png", "jpg", "jpeg", "gif", "webp", "bmp", "svg", "ico")
_BOILERPLATE = re.compile(
    r"Note: the following image file is larger than.*?(?:before answering:|$)|\(image, included in this message\)|"
    r"\((?:image|file|pdf)[^)]{0,40}\)|Attached files:|Files attached:|\[Image #\d+\]|\[Pasted text[^\]]*\]", re.S)
_SEP = r"[\\/]"
_WORD = r"[0-9A-Za-z_.()+~$%-]"
_QUOTED_PATH = re.compile(r'@?"([A-Za-z]:' + _SEP + r'[^"\n]{1,300}|[^"\n]{0,300}' + _SEP + r'[^"\n]{1,300})"')
# The look-behind keeps the relative-path branch from restarting inside every long word.
_PATH = re.compile(
    r"@?(?:[A-Za-z]:)?(?:" + _SEP + r"{1,2}" + _WORD + r"+){2,}" + _SEP + r"?"
    r"|@?[A-Za-z]:" + _SEP + _WORD + r"*"
    r"|@?(?<![0-9A-Za-z_.-])(?:[0-9A-Za-z_.-]+" + _SEP + r"){2,}[0-9A-Za-z_.-]*")
_URL = re.compile(r"https?://(\S+)")
_DATE_OR_LONG_NUMBER = re.compile(r"(?<![0-9A-Za-z_])(?:20[0-9][0-9]|[0-9]{7,})(?![0-9A-Za-z_])")
_PASTE_NAME = re.compile(r"(paste|screenshot|image|img)[-_ ]?[0-9]", re.I)
_REPLACEMENT = chr(0xFFFD)                                  # what a decoder leaves where bytes were lost
_BROKEN = re.compile(r"(?<!\S)\S*" + _REPLACEMENT + r"\S*")
_LINE_REF = re.compile(r"#L[0-9]+(?:-L?[0-9]+)?")
_SPLIT_SEP = re.compile(_SEP)

WORD = re.compile(r"\w+")
# Latin with diacritics, Greek and Cyrillic count as letters, as in the tokenizer of the index.
_LETTER_RANGES = "".join(f"{chr(first)}-{chr(last)}" for first, last in ((0xC0, 0x24F), (0x370, 0x3FF), (0x400, 0x4FF)))
_TOKEN = re.compile("[0-9A-Za-z_" + _LETTER_RANGES + "]+")


def strip_tags(text: str) -> str:
    """Removes the blocks Claude Code and the IDE add to a message."""
    return _TAG_BLOCKS.sub(" ", text)


def is_wrapper(text: str) -> bool:
    """True for slash-command wrappers, task notices and similar texts that are not a prompt."""
    return text.startswith(_JUNK_STARTS)


def _file_name(match: re.Match[str]) -> str:
    path = match.group(1) if match.lastindex else match.group(0)
    name = _SPLIT_SEP.split(path.rstrip("\\/"))[-1]
    extension = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if extension in _IMAGE_EXTENSIONS or _PASTE_NAME.match(name):
        return " "
    return f" {name} "


def clean(text: str) -> str:
    """The text as it is indexed: without attachment boilerplate, pasted-image paths and directory parts.

    File names stay. Years and long numbers go, they match everywhere.
    """
    text = _BOILERPLATE.sub(" ", text)
    if _REPLACEMENT in text:
        text = _BROKEN.sub(" ", text)                       # words damaged by a lost encoding
    text = _URL.sub(lambda m: " " + _SPLIT_SEP.sub(" ", m.group(1)) + " ", text)
    text = _QUOTED_PATH.sub(_file_name, text)
    text = _PATH.sub(_file_name, text)
    text = _LINE_REF.sub(" ", text)
    return _DATE_OR_LONG_NUMBER.sub(" ", text)


def fold(text: str) -> str:
    """Lower case without diacritics, as the FTS5 tokenizer `unicode61` compares words."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def tokens(text: str) -> list[str]:
    """Approximates the tokenizer of the index (`unicode61`, `_` is part of a word)."""
    return _TOKEN.findall(fold(text))


def one_line(text: str) -> str:
    return " ".join(text.split())


def cut(text: str, limit: int) -> str:
    """One line of at most `limit` characters, cut at a word where possible."""
    text = one_line(text)
    if len(text) <= limit:
        return text
    head = text[: limit - 1]
    space = head.rfind(" ")
    if space > limit * 0.6:
        head = head[:space]
    return head.rstrip(" ,;:.-") + "…"
