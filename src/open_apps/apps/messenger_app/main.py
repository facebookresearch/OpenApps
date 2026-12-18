"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.
"""
from fasthtml.common import *
from dataclasses import dataclass
from datetime import datetime
import random
import ast
import json
import re
import zlib
from urllib.parse import quote

from fastlite import NotFoundError
from starlette.responses import RedirectResponse

from open_apps import i18n
from open_apps.apps.contacts_app import main as contacts_app
from open_apps.apps.start_page.helper import create_logo_header
from open_apps.frontend import local_hdrs
from open_apps.handles import format_handle, handle_kind, normalize_handle
from open_apps.theme import theme_asset, theme_style


@dataclass
class Thread:
    """One conversation, keyed by who it is with.

    ``handle`` is the other party's phone number or email (normalised, see
    ``open_apps.handles``), or ``group:<slug>`` for a group chat. Each sender is
    ``"you"`` or a handle. No names are stored anywhere in the messenger: what a
    thread or sender is called comes from the Contacts app at draw time, so
    saving an unknown number names its thread, and renaming a contact renames
    it everywhere, without the messenger's state -- the scoring surface --
    changing at all.
    """
    handle: str
    messages: list[str]
    senders: list[str]
    timestamps: list[str]


# Group chats: key -> {"title", "members"}. Seeded from config beside the
# threads rather than inside one, so a `+threads` content pack
# (open_apps.utils.merge_plus_keys) can still append messages to a group chat:
# list values concatenate, dict values would be overwritten wholesale.
_groups: dict[str, dict] = {}

# Fixed replies, keyed by handle. Everyone else answers at random, as before.
# A content pack may override both (`fixed_replies`, `bot_replies`) in its own
# language; the reply is never part of a task's target state
# (`AppStateComparison` drops one auto-reply per sent message), so
# translating it cannot move a reward.
FIXED_REPLIES = {
    "+15550100002": "Yes, let's play on Saturday!",  # Bob
    "+15550100001": "Yes, I want to play badminton!",  # Alice
}

BOT_REPLIES = ["I'm a bot!", "I'm a human!", "What's up?", "The stock market is crazy today!"]

logo_title_container = None

# Set up the app, including daisyui and tailwind for the chat component
_base_chat_script = (
    Script("""
    function scrollToBottom() {
        const container = document.querySelector('#chat-container');
        if (container) {
            // Add smooth scrolling behavior
            container.scrollTo({
                top: container.scrollHeight,
                behavior: 'smooth'
            });
        }
    }
    
    // Scroll to a specific message
    function scrollToMessage(messageId) {
        console.log("Scrolling to message:", messageId);  // Debug log
        const message = document.getElementById(messageId);
        if (message) {
            // Make all messages visible before scrolling
            document.querySelectorAll('.chat').forEach(el => {
                el.style.display = '';
            });
            
            // Clear search highlight from all messages
            document.querySelectorAll('.search-highlight').forEach(el => {
                el.classList.remove('search-highlight');
            });
            
            // Add highlight to this message only
            message.classList.add('search-highlight');
            
            // Scroll to the message
            message.scrollIntoView({ behavior: 'smooth', block: 'center' });
            
            // Flash effect to highlight the message
            message.classList.add('flash-highlight');
            setTimeout(() => {
                message.classList.remove('flash-highlight');
            }, 1500);
        } else {
            console.error("Message not found:", messageId);  // Debug log
        }
    }
    
    // Initial load scroll
    document.addEventListener('DOMContentLoaded', scrollToBottom);
    
    // Watch for DOM changes in the chat container
    const observer = new MutationObserver(function(mutations) {
        scrollToBottom();
    });
    
    document.addEventListener('DOMContentLoaded', function() {
        console.log("DOM loaded");  // Debug log
        
        const chatContainer = document.querySelector('#chat-container');
        if (chatContainer) {
            observer.observe(chatContainer, {
                childList: true,
                subtree: true
            });
        }
        
        // Set up search toggle functionality
        const searchToggle = document.getElementById('search-toggle');
        const searchBar = document.getElementById('search-bar');
        
        if (searchToggle && searchBar) {
            searchToggle.addEventListener('click', function() {
                searchBar.classList.toggle('hidden');
                if (!searchBar.classList.contains('hidden')) {
                    document.getElementById('search-input').focus();
                } else {
                    // Clear search when hiding the search bar
                    clearSearch();
                }
            });
        }
        
        // Add global function for search result clicks
        window.handleSearchResultClick = function(messageId) {
            console.log("Search result clicked:", messageId);  // Debug log
            scrollToMessage(messageId);
        };
    });
    
    // HTMX specific handlers
    document.body.addEventListener('htmx:beforeSwap', function(evt) {
        if (evt.detail.target.id === 'chatlist') {
            evt.detail.shouldSwap = true;
            evt.detail.isSettled = true;
        }
    });
    
    document.body.addEventListener('htmx:afterSwap', function(evt) {
        if (evt.detail.target.id === 'chatlist') {
            scrollToBottom();
        }
    });
    
    // Search functionality
    function searchMessages() {
        const searchTerm = document.getElementById('search-input').value.toLowerCase();
        if (searchTerm === '') {
            clearSearch();
            return;
        }
        
        const chatMessages = document.querySelectorAll('.chat');
        let matchCount = 0;
        let searchResults = [];
        
        // First clear all message IDs and highlights
        chatMessages.forEach((message, index) => {
            message.id = `msg-${index}`;  // Assign IDs to all messages for later reference
            message.classList.remove('search-highlight');
        });
        
        chatMessages.forEach((chatMessage, index) => {
            const bubble = chatMessage.querySelector('.chat-bubble');
            const messageText = bubble.textContent.toLowerCase();
            const isUser = chatMessage.classList.contains('chat-end');
            
            // Get the sender name from the chat-header
            const headerText = chatMessage.querySelector('.chat-header').textContent;
            const sender = isUser ? (window.msgI18n || {}).you || 'You' : headerText.trim();
            
            // Include the timestamp in search results (now with date)
            const timestamp = chatMessage.querySelector('.chat-footer').textContent;
            
            if (messageText.includes(searchTerm)) {
                // Show and highlight matching messages
                chatMessage.style.display = '';
                chatMessage.classList.add('search-highlight');
                
                // Add to search results
                matchCount++;
                
                // Create preview text with highlighting
                let previewText = messageText;
                if (previewText.length > 40) {
                    // Find position of search term
                    const pos = previewText.indexOf(searchTerm);
                    // Create snippet with context around the match
                    const start = Math.max(0, pos - 15);
                    const end = Math.min(previewText.length, pos + searchTerm.length + 15);
                    previewText = (start > 0 ? '...' : '') + 
                                previewText.substring(start, end) + 
                                (end < previewText.length ? '...' : '');
                }
                
                // Add to search results array
                searchResults.push({
                    messageId: `msg-${index}`,
                    sender: sender,
                    preview: previewText,
                    timestamp: timestamp,
                    text: messageText
                });
            } else {
                // Hide non-matching messages
                chatMessage.style.display = 'none';
            }
        });
        
        // The rest of the function remains the same
        // Localized templates come from the page (`i18n_script`); the
        // English ones are the fallback.
        const t = window.msgI18n || {};
        const template = matchCount === 0
            ? (t.results_none || 'No results for "{q}"')
            : matchCount === 1
                ? (t.results_one || '{n} result for "{q}"')
                : (t.results_many || '{n} results for "{q}"');
        document.getElementById('search-results').textContent =
            template.replace('{n}', matchCount).replace('{q}', searchTerm);
        
        const searchResultsContainer = document.getElementById('search-results-container');
        searchResultsContainer.innerHTML = '';
        
        if (searchResults.length > 0) {
            searchResults.forEach(result => {
                const resultItem = document.createElement('div');
                resultItem.className = 'search-result-item p-2 hover:bg-base-300 rounded cursor-pointer flex flex-col';
                resultItem.setAttribute('onclick', `window.handleSearchResultClick('${result.messageId}')`);
                
                const headerEl = document.createElement('div');
                headerEl.className = 'font-bold text-sm flex justify-between';
                
                const senderEl = document.createElement('span');
                senderEl.textContent = result.sender;
                
                const timeEl = document.createElement('span');
                timeEl.className = 'text-xs opacity-70';
                timeEl.textContent = result.timestamp;
                
                headerEl.appendChild(senderEl);
                headerEl.appendChild(timeEl);
                
                const previewEl = document.createElement('div');
                previewEl.className = 'text-sm';
                previewEl.textContent = result.preview;
                
                resultItem.appendChild(headerEl);
                resultItem.appendChild(previewEl);
                searchResultsContainer.appendChild(resultItem);
            });
        }
        
        if (searchTerm === '') {
            clearSearch();
        } else if (matchCount > 0) {
            const firstHighlight = document.querySelector('.search-highlight');
            if (firstHighlight) {
                firstHighlight.scrollIntoView({ behavior: 'smooth', block: 'center' });
            }
        }
    }
    
    function clearSearch() {
        document.getElementById('search-input').value = '';
        
        // Clear search results
        document.getElementById('search-results').textContent = '';
        document.getElementById('search-results-container').innerHTML = '';
        
        // Restore all messages to their original state
        const chatMessages = document.querySelectorAll('.chat');
        chatMessages.forEach(chatMessage => {
            chatMessage.style.display = '';
            chatMessage.classList.remove('search-highlight');
        });
        
        scrollToBottom();
    }
    """)
)
_base_hdrs = (
    # Pico and htmx served from apps/assets/vendor rather than a CDN. This app
    # previously loaded picolink (Pico from jsdelivr) plus htmx 1.9.10 from
    # unpkg, on top of the htmx 2.0.4 FastHTML injects by default -- two htmx
    # versions racing on a page, both of which vanish on an offline host.
    *local_hdrs(),
    Script(src="https://cdn.tailwindcss.com"),
    Link(
        rel="stylesheet",
        href="https://cdn.jsdelivr.net/npm/daisyui@4.11.1/dist/full.min.css",
    ),
    Link(
        rel="stylesheet",
        href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css",
    ),
    _base_chat_script,
)
# The app renders as a narrow, phone-width column. `set_environment` appends
# the active `layout-<name>` to this so layout CSS can reach <body> itself --
# `split_inbox` needs two panes side by side, which `max-w-lg` cannot fit.
_DEFAULT_BODY_CLS = "p-4 max-w-lg mx-auto"
app = FastHTML(hdrs=_base_hdrs, cls=_DEFAULT_BODY_CLS, default_hdrs=False)

# Static, theme-agnostic component styles. Colors and fonts are design tokens
# from the shared theme (`config/apps/theme/`), emitted per-request by
# `messenger_theme()`.
#
# The chat surface maps onto generic tokens rather than bubble-specific ones:
# the outgoing bubble is the primary action color, the incoming bubble is the
# surface color, and the transcript sits on the page background. Keeping the
# vocabulary generic is what lets a theme file stay app-agnostic -- no theme
# has to know this app has bubbles.
#
# `!important` throughout: daisyUI ships utility classes on these same
# elements and would otherwise win.
_COMPONENT_STYLES = Style(
    """
    /* Page frame. Pico (`:where(:root)`) and daisyUI (`:root, [data-theme]`)
       both paint the root element from their own palettes, and the body is a
       `max-w-lg` column, so a dark theme used to sit in a white page.
       `html:root` out-ranks both. */
    html:root {
        background-color: var(--color-bg);
        color: var(--color-fg);
        /* daisyUI 4 reads every base/brand colour as
           `var(--fallback-XX, oklch(var(--XX)))`, so defining the fallbacks
           routes all of them -- bg-base-*, text-base-content, btn, input --
           to the theme tokens, in any CSS colour format. Without this daisyUI
           also followed the OS dark preference on its own. */
        --fallback-b1: var(--color-bg);
        --fallback-b2: var(--color-surface);
        --fallback-b3: color-mix(in srgb, var(--color-fg) 10%, var(--color-bg));
        --fallback-bc: var(--color-fg);
        --fallback-p: var(--color-primary);
        --fallback-pc: var(--color-on-primary);
        --fallback-s: var(--color-accent);
        --fallback-sc: var(--color-bg);
        --fallback-a: var(--color-accent);
        --fallback-ac: var(--color-bg);
        --fallback-n: var(--color-neutral);
        --fallback-nc: var(--color-btn-fg);
        --fallback-er: var(--color-danger);
        --fallback-erc: var(--color-bg);
    }
    /* Pico's variables, bridged onto the tokens (as todo and the shop do). On
       <body>: Pico declares them on `:root:not([data-theme=dark])`, which
       out-ranks `:root`, while a value on <body> shadows it for everything
       inside. */
    body {
        background-color: var(--color-bg);
        color: var(--color-fg);
        --pico-background-color: var(--color-bg);
        --pico-color: var(--color-fg);
        --pico-muted-color: var(--color-muted);
        --pico-muted-border-color: var(--color-border);
        --pico-h1-color: var(--color-fg);
        --pico-h2-color: var(--color-fg);
        --pico-h3-color: var(--color-fg);
        --pico-font-family: var(--font-family);
        --pico-border-radius: var(--radius);
        --pico-primary: var(--color-primary);
        --pico-primary-background: var(--color-primary);
        --pico-primary-border: var(--color-primary);
        --pico-primary-inverse: var(--color-on-primary);
        --pico-primary-focus: color-mix(in srgb, var(--color-primary) 35%, transparent);
        --pico-form-element-background-color: var(--color-bg);
        --pico-form-element-border-color: var(--color-border);
        --pico-form-element-color: var(--color-fg);
        --pico-form-element-placeholder-color: var(--color-muted);
        --pico-form-element-active-background-color: var(--color-bg);
        --pico-form-element-active-border-color: var(--color-primary);
        --pico-form-element-focus-color: color-mix(in srgb, var(--color-primary) 35%, transparent);
        --pico-card-background-color: var(--color-surface);
    }
    /* Global text styling */
    h1, h2, h3, p, div {
        font-family: var(--font-family) !important;
        color: var(--color-fg) !important;
    }

    /* Message list specific styling */
    .text-2xl {
        font-size: calc(var(--font-size-base) * 1.5) !important;
    }

    .text-sm {
        font-size: var(--font-size-sm) !important;
    }

    /* Chat specific styling */
    .chat .chat-header {
        font-family: var(--font-family) !important;
        color: var(--color-muted) !important;
        margin-bottom: calc(var(--font-size-sm) * 0.5);
    }

    .chat .chat-bubble {
        font-family: var(--font-family) !important;
        font-size: var(--font-size-sm) !important;
        color: var(--color-fg) !important;
        padding: calc(var(--font-size-sm) * 0.75) var(--font-size-sm);
        min-height: calc(var(--font-size-sm) * 2);
        display: flex;
        align-items: center;
    }
    .input {
        font-family: var(--font-family) !important;
        font-size: var(--font-size-sm) !important;
        color: var(--color-fg) !important;
        background-color: var(--color-bg) !important;
    }

    /* Chat bubbles. `.chat` in the selector is load-bearing: `.chat
       .chat-bubble` above also sets `color` with !important, and between two
       !important rules the more specific one wins -- a bare
       `.chat-bubble-primary` lost, leaving `--color-fg` (near-black) text on
       the `--color-primary` fill of every sent message. */
    .chat .chat-bubble-primary {
        background-color: var(--color-primary) !important;
        color: var(--color-on-primary) !important;
    }

    .chat .chat-bubble-secondary {
        background-color: var(--color-surface) !important;
    }

    /* daisyUI paints these from its own palette, which no token can reach. */
    .bg-base-100, .bg-base-200 {
        background-color: var(--color-surface) !important;
    }
"""
)


def set_environment(config):
    """Set environment variables for the messenger app"""
    global app, logo_title_container, message_history_db
    # Put the layout on <body> rather than on an inner div: the width cap that
    # makes this app phone-shaped lives on <body>, and a descendant cannot
    # widen its own ancestor. Re-applied on every call, so an MCP
    # `reconfigure` layout swap lands too.
    layout = getattr(config.messenger, "layout", "default")
    app.bodykw["cls"] = f"{_DEFAULT_BODY_CLS} layout-{layout}"
    # if getattr(config.messenger, 'no_css', False):
    #     app.hdrs = ()
    #     app.config = config
    #     db = database(app.config.messenger.database_path)
    #     message_history_db = db.create(Messages, pk="user")
    #     populate_database(config, message_history_db)
    #     user_logo_url, group_logo_url = app.config.start_page.apps.messages.user_icon, app.config.start_page.apps.messages.group_icon
    #     user_logo = Img(src=user_logo_url, cls="h-10 mr-3")
    #     group_logo = Img(src=group_logo_url, cls="h-10 mr-3")
    #     logo_title_container = create_logo_header(
    #         app_config=config.start_page.apps.codeeditor,
    #         base_url="/messages",
    #         current_file_path=__file__
    #     )
    #     return
    # Note: in future implementations, we might need to preserve
    # the order of the style files, scripts and links to prevent conflicts
    app.hdrs = (*_base_hdrs, _COMPONENT_STYLES)
    app.config = config
    # create database
    db = database(app.config.messenger.database_path)
    message_history_db = db.create(Thread, name="threads", pk="handle")
    # set_environment runs again on reset; clear before re-seeding rather
    # than colliding on the seeded keys.
    message_history_db.delete_where()
    populate_database(config, message_history_db)
    logo_title_container = create_logo_header(
        app_config=config.start_page.apps.messages,
        apps_config=config,
        base_url="/messages",
        current_file_path=__file__
    )

def messenger_theme():
    """The active theme's `:root` token block.

    Rendered into the page body (not `app.hdrs`) so live `reconfigure` theme
    swaps take effect without rebuilding the headers.
    """
    return theme_style(app.config, "messenger")


# ---- UI language -------------------------------------------------------
# UI strings live in the content packs as flat `*_label` keys (the openbanking
# pattern): English in `content/default.yaml`, overridden by `german.yaml` /
# `mandarin.yaml`, with the English text as the fallback here so a pack that
# predates a key still renders the reference page. Shared strings ("Return to
# List of Apps", "Search") come from `open_apps.i18n`. Stored messages and
# timestamps are never rewritten -- only how they are displayed -- so
# `/messages_all` and every reward see the same state in every language.


def _content():
    config = getattr(app, "config", None)
    return config.messenger if config is not None else None


def language() -> str:
    return i18n.language_of(_content())


def L(key: str, default: str) -> str:
    """This app's UI string `key` in the active pack's language."""
    return i18n.label(_content(), key, default)


def shared(key: str) -> str:
    return i18n.t(key, language())


def _pack_value(key):
    cfg = _content()
    return cfg.get(key) if cfg is not None and hasattr(cfg, "get") else None


def i18n_script():
    """The search script's strings (it runs in the browser, so it cannot
    call `L`). English fallbacks live in the script itself."""
    strings = {
        "you": L("you_label", "You"),
        "results_none": L("search_no_results_label", 'No results for "{q}"'),
        "results_one": L("search_one_result_label", '{n} result for "{q}"'),
        "results_many": L("search_results_label", '{n} results for "{q}"'),
    }
    return Script(f"window.msgI18n = {json.dumps(strings, ensure_ascii=False)};")


def _html_attrs(req):
    """`<html lang>` from the pack and `data-theme` from the theme's tone, per
    request. `data-theme` pins both Pico and daisyUI to the theme's palette
    rather than the OS's `prefers-color-scheme`; the bridges in
    `_COMPONENT_STYLES` then map their colours onto the tokens."""
    config = getattr(app, "config", None)
    if config is None:
        return
    req.htmlkw["lang"] = i18n.html_lang(language())
    tone = theme_asset(config, "messenger", "tone", "light")
    req.htmlkw["data-theme"] = "dark" if tone == "dark" else "light"


app.before.append(_html_attrs)


def populate_database(config, db):
    """Seed the threads (and group metadata) from the content pack.

    A pack still in the old name-keyed ``chat_history`` shape is refused:
    only ``threads``/``groups`` are read, so it would otherwise seed an empty
    messenger without a word.
    """
    if getattr(config.messenger, "chat_history", None) is not None:
        raise ValueError(
            "This messenger content pack uses the old `chat_history` format, keyed by "
            "contact name. Threads are now keyed by handle (a phone number in E.164 or "
            "a lowercased email): `threads: {\"+15550100001\": [[text, sender, "
            "timestamp], ...]}`, where sender is \"you\" or a handle, with group chats "
            "under `groups: {\"group:<id>\": {title, members: [handles]}}`. Names "
            "come from the Contacts app. See config/apps/messenger/content/default.yaml."
        )
    _groups.clear()
    for key, group in (getattr(config.messenger, "groups", None) or {}).items():
        _groups[str(key)] = {
            "title": str(group.get("title") or key),
            "members": [str(m) for m in (group.get("members") or [])],
        }
    for key, rows in (getattr(config.messenger, "threads", None) or {}).items():
        db.insert(
            Thread(
                handle=str(key),
                messages=[str(r[0]) for r in rows],
                senders=[str(r[1]) for r in rows],
                timestamps=[str(r[2]) for r in rows],
            )
        )


def add_new_message_to_history(key, message, sender, timestamp):
    """Append one message to the thread at ``key`` (a handle or group key)."""
    chat_history = message_history_db[key]
    messages = ast.literal_eval(chat_history.messages)
    messages.append(message)
    senders = ast.literal_eval(chat_history.senders)
    senders.append(sender)
    timestamps = ast.literal_eval(chat_history.timestamps)
    timestamps.append(timestamp)
    chat_history.messages = messages
    chat_history.senders = senders
    chat_history.timestamps = timestamps
    message_history_db.update(chat_history)

# --- Presentation helpers ---------------------------------------------------
# Everything below only changes how stored values are *displayed*. The
# database and `/messages_all` keep the raw strings, and task checks strip
# timestamps before comparing (`_remove_timestamp_from_messenger`), so none of
# this reaches a reward.

# Content files mix "Sep 17, 09:32AM", "Apr 16, 9:00 AM" and the
# `strftime("%b %d, %I:%M %p")` of freshly sent messages. One pattern covers
# all three; anything else is shown verbatim rather than guessed at.
_TIMESTAMP_RE = re.compile(
    r"^\s*([A-Za-z]{3})\s+(\d{1,2}),\s*(\d{1,2}):(\d{2})\s*([AaPp][Mm])\s*$"
)


def _parse_timestamp(timestamp):
    match = _TIMESTAMP_RE.match(timestamp or "")
    if not match:
        return None
    month, day, hour, minute, meridiem = match.groups()
    return month.title(), int(day), int(hour), minute, meridiem.upper()


_MONTH_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _time_fields(parsed):
    """The format fields a pack's `time_format` / `date_format` can use.

    `month` is the pack's `month_abbr` entry for the stored English
    abbreviation; `hour` is 12-hour and `hour24` zero-padded 24-hour;
    `meridiem` is the pack's `meridiem_labels` entry for AM/PM."""
    month, day, hour, minute, meridiem = parsed
    names = _pack_value("month_abbr")
    if month in _MONTH_ABBR and names is not None and len(names) == 12:
        month = str(names[_MONTH_ABBR.index(month)])
    hour24 = hour % 12 + (12 if meridiem == "PM" else 0)
    labels = _pack_value("meridiem_labels")
    shown = labels.get(meridiem) if labels is not None and hasattr(labels, "get") else None
    return {
        "month": month,
        "day": day,
        "hour": hour,
        "hour24": f"{hour24:02d}",
        "minute": minute,
        "meridiem": str(shown) if shown else meridiem,
    }


def display_time(timestamp):
    """One consistent in-thread format: "Sep 17, 9:32 AM" (or the pack's)."""
    parsed = _parse_timestamp(timestamp)
    if parsed is None:
        return timestamp or ""
    return L("time_format", "{month} {day}, {hour}:{minute} {meridiem}").format(
        **_time_fields(parsed)
    )


def short_date(timestamp):
    """Chat-list format: just the day, as clients show for older chats.

    Deliberately never "today -> time only": that would make the list depend
    on the date an eval runs, and no seeded conversation is from today.
    """
    parsed = _parse_timestamp(timestamp)
    if parsed is None:
        return timestamp or ""
    return L("date_format", "{month} {day}").format(**_time_fields(parsed))


def is_group_chat(key):
    return str(key).startswith("group:")


def person_name(handle):
    """What to call a sender or the other end of a thread: "you", the contact
    name if the handle is saved, else the formatted number -- the way a phone
    labels a stranger. Falls back to formatting alone when the Contacts app
    has not been set up (the messenger served on its own)."""
    if handle == "you":
        # Lower-case: the label sits in the DOM (visually hidden) above each
        # of your own bubbles, where it always read "you".
        return L("you_sender_label", "you")
    if contacts_app.contacts is not None:
        return contacts_app.contact_name(handle)
    value = normalize_handle(handle)
    return format_handle(value) if value else str(handle)


def thread_title(key):
    """A group's configured title, or the person the thread is with."""
    if is_group_chat(key):
        return _groups.get(key, {}).get("title", key)
    return person_name(key)


def saved_contact(key):
    """The contact a direct thread is with, or None (unknown, or a group)."""
    if is_group_chat(key) or contacts_app.contacts is None:
        return None
    return contacts_app.contact_for_handle(key)


def contact_link(label, contact, cls, testid):
    """A known person's name as a plain link to their card. Full-page
    navigation, so the window chrome comes along; the accessible name says
    where it goes."""
    return A(
        label,
        href=f"/contacts/{contact.id}",
        cls=cls,
        aria_label=L("view_contact_label", "View contact: {name}").format(name=label),
        data_testid=testid,
    )


def thread_url(key):
    # `+`, `@` and `:` are legal in a path segment, so keys stay readable.
    return f"/messages/{quote(key, safe='+@:')}"


def _get_thread(key):
    try:
        return message_history_db[key]
    except NotFoundError:
        return None


def group_members(senders):
    """Distinct other participants of a conversation, in order of first message."""
    members = []
    for sender in senders:
        if sender != "you" and sender not in members:
            members.append(sender)
    return members


def initials(name):
    """Up to two letters: first letters of the first two words, else the first letter."""
    words = [w for w in re.split(r"[\s_\-]+", name.strip()) if w]
    if not words:
        return "?"
    if len(words) == 1:
        return words[0][0].upper()
    return (words[0][0] + words[1][0]).upper()


# How many `.avatar-tone-N` classes `_LAYOUT_STYLES` defines.
AVATAR_TONES = 6


def avatar_tone(name):
    """Stable per name across processes -- `hash()` is salted per run, and a
    contact changing colour between episodes would be a spurious cue."""
    return zlib.crc32(name.encode("utf-8")) % AVATAR_TONES


def _looks_like_handle(name):
    return bool(name) and (name[0] in "+0123456789" or "@" in name)


def _avatar_disc(name, extra_cls=""):
    # An unsaved number gets a person glyph: "+(" is not a monogram.
    content = I(cls="fas fa-user msg-avatar-glyph") if _looks_like_handle(name) else initials(name)
    return Span(
        content,
        cls=f"msg-avatar-disc avatar-tone-{avatar_tone(name)} {extra_cls}".strip(),
    )


def Avatar(name, members=None, size="list"):
    """Initials in a theme-tinted disc; group chats get two overlapping discs.

    `aria-hidden`: the name sits right next to it in every placement, so the
    letters would only prefix each accessible name with noise ("A Alice").
    `.msg-avatar` is kept so compact_list can hide avatars wholesale.
    """
    if members is not None and len(members) >= 2:
        content = (
            _avatar_disc(members[0], "msg-avatar-back"),
            _avatar_disc(members[1], "msg-avatar-front"),
        )
        shape = "is-group"
    else:
        content = (_avatar_disc(name),)
        shape = "is-single"
    return Div(*content, cls=f"msg-avatar msg-avatar-{size} {shape}", aria_hidden="true")


def message_runs(senders):
    """(first_in_run, last_in_run) for each message.

    A run is consecutive messages from one sender; clients show the sender
    once per run and tuck the bubbles together.
    """
    flags = []
    for i, sender in enumerate(senders):
        first = i == 0 or senders[i - 1] != sender
        last = i == len(senders) - 1 or senders[i + 1] != sender
        flags.append((first, last))
    return flags


# Chat message component (renders a chat bubble)
def ChatMessage(message, sender, timestamp=None, first_in_run=True, last_in_run=True, link_sender=False):
    """One message. Every message keeps its sender label and time in the DOM
    -- the search script reads both, and an agent reading the accessibility
    tree should not lose who said what -- while `_LAYOUT_STYLES` decides which
    of them a sighted user sees (`msg-first` / `msg-last`).

    ``link_sender`` (group chats) makes a saved sender's label a link to their
    contact card -- but only where the label is shown: a visually hidden link
    would still take a Tab stop."""
    outgoing = sender == "you"
    if outgoing:
        bubble_class = "chat-bubble-primary"
        chat_class = "chat-end"
    else:
        bubble_class = "chat-bubble-secondary"
        chat_class = "chat-start"
    if timestamp is None:
        timestamp = datetime.now().strftime("%b %d, %I:%M %p")  # Format: Apr 16, 10:30 AM
    run_cls = (" msg-first" if first_in_run else "") + (" msg-last" if last_in_run else "")
    label = person_name(sender)
    contact = saved_contact(sender) if link_sender and not outgoing else None
    label_shown = first_in_run or current_layout() == "compact_list"
    if contact is not None and label_shown:
        header = Div(contact_link(label, contact, "msg-sender-link", "sender-contact-link"), cls="chat-header")
    else:
        header = Div(label, cls="chat-header")
    bubble = Div(message, cls=f"chat-bubble {bubble_class}")
    footer = Div(display_time(timestamp), cls="chat-footer")
    # compact_list sets the time on the sender's line, above the text, so
    # the DOM follows suit there; the bubble layouts put it under the bubble.
    if current_layout() == "compact_list":
        parts = (header, footer, bubble)
    else:
        parts = (header, bubble, footer)
    return Div(cls=f"chat {chat_class}{run_cls}")(
        # Incoming messages carry the sender's avatar beside the run's last
        # bubble, the way Messenger and iMessage do.
        None if outgoing else Div(Avatar(label, size="inline"), cls="chat-image"),
        *parts,
        Hidden(message, name="messages"),
    )

# The input field for the user message. Also used to clear the
# input field after sending a message via an OOB swap
def ChatInput():
    return Input(
        name="msg",
        id="msg-input",
        placeholder=L("type_message_label", "Type a message"),
        cls="input msg-compose-input",
        hx_swap_oob="true",
    )

# Search bar component with results area
def SearchBar():
    return Div(
        id="search-bar",
        cls="hidden msg-search"
    )(
        Div(cls="msg-search-row")(
            Input(
                id="search-input",
                placeholder=L("search_messages_label", "Search messages..."),
                cls="input msg-search-input",
                onkeyup="searchMessages()"
            ),
            Button(
                I(cls="fas fa-times", aria_hidden="true"),
                cls="msg-icon-btn",
                aria_label=L("clear_search_label", "Clear search"),
                onclick="clearSearch()",
                type="button"
            )
        ),
        Div(id="search-results", cls="msg-search-count"),
        Div(
            id="search-results-container", 
            cls="msg-search-results"
        )
    )

def current_layout():
    """The active structure variant from `config/apps/messenger/layout/`.

    Both variants keep `/messages` and `/messages/{handle}/` resolving and
    leave `#chatlist` in place, so tasks and rewards (which read
    `/messages_all`) are unaffected.
    """
    config = getattr(app, "config", None)
    if config is None:
        return "default"
    return getattr(config.messenger, "layout", "default")


# Messenger's own look, layered over daisyUI and Pico. Every colour, font,
# radius and spacing is a theme token (`config/apps/theme/`), so the same
# rules hold in dark, solarized, mono and challenging_font.
#
# Selectors are anchored on ids and app classes rather than daisyUI's: the
# daisyUI/Tailwind stylesheets come from a CDN an offline eval node never
# reaches, so these rules have to lay the page out on their own, and when
# the CDN *does* load they have to outrank it (`#chatlist ...`, or
# `!important` where the rule being replaced carries it).
#
# Radii are multiples of `--radius`, including the "pill" shapes
# (`--radius * 999`): a theme that squares everything off (mono, radius 0)
# squares these off too instead of being overridden by a hard-coded circle.
_VISUALLY_HIDDEN = """
        position: absolute !important;
        width: 1px !important;
        height: 1px !important;
        margin: -1px !important;
        padding: 0 !important;
        overflow: hidden !important;
        clip: rect(0 0 0 0) !important;
        white-space: nowrap !important;
        border: 0 !important;
"""

_LAYOUT_STYLES = Style("""
    /* ---------- Chat list (all layouts) ---------- */
    .msg-list { display: flex; flex-direction: column; gap: 2px; }
    .msg-list .msg-link {
        display: block;
        color: inherit;
        text-decoration: none;
        border-radius: calc(var(--radius) * 1.25);
    }
    .msg-list .msg-link:focus-visible { outline: 2px solid var(--color-primary); outline-offset: 2px; }
    .msg-row {
        display: flex;
        align-items: center;
        gap: calc(var(--space) * 1.5);
        padding: var(--space) calc(var(--space) * 1.25);
        border-radius: calc(var(--radius) * 1.25);
        transition: background-color 0.12s ease;
    }
    .msg-link:hover .msg-row { background-color: color-mix(in srgb, var(--color-fg) 6%, var(--color-bg)); }
    /* The open conversation, in whichever pane shows the list. A tint of the
       primary colour survives every theme, unlike daisyUI's base-200. */
    .msg-row.is-selected {
        background-color: color-mix(in srgb, var(--color-primary) 16%, var(--color-surface)) !important;
    }
    .msg-row-body { flex: 1 1 auto; min-width: 0; }
    .msg-row-top { display: flex; align-items: baseline; gap: var(--space); }
    /* Name truncates before it can run into the time; the time never wraps. */
    .msg-list .msg-row-name {
        flex: 1 1 auto;
        min-width: 0;
        margin: 0;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
        font-size: var(--font-size-base);
        font-weight: 600;
        line-height: 1.3;
    }
    .msg-row-time {
        flex: none;
        white-space: nowrap;
        font-family: var(--font-family);
        font-size: calc(var(--font-size-sm) * 0.86);
        color: var(--color-muted);
    }
    .msg-list .msg-row-preview {
        margin: 2px 0 0;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
        font-size: var(--font-size-sm);
        line-height: 1.35;
        color: var(--color-muted) !important;
    }

    /* ---------- Avatars ---------- */
    .msg-avatar { position: relative; flex: none; display: inline-flex; }
    .msg-avatar-list { width: 3rem; height: 3rem; }
    .msg-avatar-header { width: 2.5rem; height: 2.5rem; }
    .msg-avatar-inline { width: 1.75rem; height: 1.75rem; }
    .msg-avatar-disc {
        --tone: var(--color-primary);
        display: flex;
        align-items: center;
        justify-content: center;
        width: 100%;
        height: 100%;
        border-radius: calc(var(--radius) * 999);
        background-color: color-mix(in srgb, var(--tone) 22%, var(--color-bg));
        color: color-mix(in srgb, var(--tone) 70%, var(--color-fg));
        font-family: var(--font-family);
        font-size: calc(var(--font-size-base) * 1.05);
        font-weight: 600;
        line-height: 1;
        user-select: none;
    }
    .msg-avatar-header .msg-avatar-disc { font-size: var(--font-size-sm); }
    .msg-avatar-inline .msg-avatar-disc { font-size: calc(var(--font-size-sm) * 0.8); }
    /* Group chats: two members' discs, overlapped. */
    .msg-avatar.is-group .msg-avatar-disc {
        position: absolute;
        width: 68%;
        height: 68%;
        font-size: calc(var(--font-size-sm) * 0.8);
        box-shadow: 0 0 0 2px var(--color-bg);
    }
    .msg-avatar.is-group .msg-avatar-back { top: 0; left: 0; }
    .msg-avatar.is-group .msg-avatar-front { right: 0; bottom: 0; }
    .avatar-tone-0 { --tone: var(--color-primary); }
    .avatar-tone-1 { --tone: var(--color-accent); }
    .avatar-tone-2 { --tone: var(--color-danger); }
    .avatar-tone-3 { --tone: var(--color-neutral); }
    .avatar-tone-4 { --tone: color-mix(in srgb, var(--color-primary) 50%, var(--color-danger)); }
    .avatar-tone-5 { --tone: color-mix(in srgb, var(--color-accent) 50%, var(--color-neutral)); }

    /* ---------- List page + "Return to List of Apps" ---------- */
    .msg-list-page { padding: var(--space) 0; }
    /* Base: a small tonal button, which split_inbox and compact_list quiet
       further below. `default` renders `.is-prominent` instead (see
       `return_to_apps_link`). Pico styles [role=button] as a primary
       button, hence the !important resets. */
    a.msg-apps-link[role="button"] {
        display: inline-flex;
        align-items: center;
        gap: calc(var(--space) * 0.75);
        width: auto;
        margin: calc(var(--space) * 2) 0 0 calc(var(--space) * 1.25);
        padding: calc(var(--space) * 0.625) calc(var(--space) * 1.5);
        border: 0 !important;
        border-radius: calc(var(--radius) * 999);
        box-shadow: none !important;
        background: color-mix(in srgb, var(--color-fg) 6%, var(--color-bg)) !important;
        color: var(--color-fg) !important;
        font-family: var(--font-family);
        font-size: var(--font-size-sm) !important;
        font-weight: 500;
        line-height: 1.3;
        text-decoration: none;
    }
    a.msg-apps-link[role="button"]:hover {
        background: color-mix(in srgb, var(--color-fg) 11%, var(--color-bg)) !important;
    }
    a.msg-apps-link[role="button"]:focus-visible { outline: 2px solid var(--color-primary); outline-offset: 2px; }
    .msg-apps-link .fa-chevron-left { font-size: 0.75em; color: var(--color-muted); }
    /* default: full-width outlined button directly under the list, at body
       size, so a screenshot agent finds the way home at a glance. */
    a.msg-apps-link.is-prominent[role="button"] {
        display: flex;
        justify-content: center;
        width: 100%;
        margin: calc(var(--space) * 2) 0 0;
        padding: calc(var(--space) * 1.25) calc(var(--space) * 2);
        border: 1px solid var(--color-fg) !important;
        border-radius: var(--radius);
        background: transparent !important;
        color: var(--color-fg) !important;
        font-size: var(--font-size-base) !important;
        font-weight: 600;
    }
    a.msg-apps-link.is-prominent[role="button"]:hover {
        background: color-mix(in srgb, var(--color-fg) 6%, var(--color-bg)) !important;
    }

    /* ---------- Page column ----------
       A thread (and the split window) is a frame with the composer at its
       foot, so it has to fit in the window: the page is one column exactly
       the window's height -- less the title bar, the dock's reserved space
       and the body's padding -- with the header on top and the frame taking
       what is left, up to the 80vh it always had. A fixed 80vh ignored the chrome: at 1280x800
       the page ran 40px past the window and the message input sat under the
       dock, where a click on it opened a dock app instead. Flex rather than a
       calc of the header's height, so a theme's larger type cannot push the
       composer back under. */
    .msg-page.is-framed {
        display: flex;
        flex-direction: column;
        /* 2rem: the body's own `p-4`, top and bottom. It is a Tailwind
           utility, so it only applies where the Tailwind CDN loads; without
           it the page just ends 2rem short of the dock. */
        height: calc(100vh - var(--oa-titlebar-h, 0px) - var(--oa-dock-space, 0px) - 2rem);
        /* A margin under the frame, so its rounded foot clears the window
           edge instead of sitting flush on it. */
        padding-bottom: var(--space);
        box-sizing: border-box;
    }
    .msg-page.is-framed > * { flex: none; }
    .msg-page.is-framed > main.msg-thread,
    .msg-page.is-framed > .messenger-split,
    .msg-page.is-framed > main.msg-split-main {
        flex: 0 1 80vh;
        min-height: 0;
        height: auto;
    }
    .msg-page.is-framed > main.msg-split-main { display: flex; flex-direction: column; }
    .msg-page.is-framed > main.msg-split-main > .messenger-split { flex: 1 1 auto; min-height: 0; height: auto; }

    /* ---------- Thread frame ---------- */
    main.msg-thread {
        display: flex;
        flex-direction: column;
        height: 80vh;
        margin: 0;
        padding: 0;
        overflow: hidden;
        background-color: var(--color-bg);
        border: 1px solid var(--color-border);
        border-radius: calc(var(--radius) * 1.5);
    }
    .msg-thread-header {
        flex: none;
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: var(--space);
        padding: var(--space) calc(var(--space) * 1.5);
        border-bottom: 1px solid var(--color-border);
        background-color: var(--color-bg);
    }
    .msg-thread-title { display: flex; align-items: center; gap: calc(var(--space) * 1.25); min-width: 0; }
    .msg-thread-name { min-width: 0; }
    .msg-thread-name h1 {
        margin: 0;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
        font-size: var(--font-size-base);
        font-weight: 600;
        line-height: 1.25;
    }
    .msg-thread-name .msg-thread-sub {
        margin: 0;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
        font-size: calc(var(--font-size-sm) * 0.9);
        line-height: 1.3;
        color: var(--color-muted) !important;
    }
    /* A saved contact's name opens their card, the way tapping the name in a
       phone's thread header does. Reads as the title until hovered. */
    /* Group chats link each saved sender's label the same way. */
    .msg-thread-name h1 a.msg-thread-contact,
    .chat .chat-header a.msg-sender-link {
        color: inherit !important;
        text-decoration: none;
        border-radius: calc(var(--radius) * 0.5);
    }
    .msg-thread-name h1 a.msg-thread-contact:hover,
    .msg-thread-name h1 a.msg-thread-contact:focus-visible,
    .chat .chat-header a.msg-sender-link:hover,
    .chat .chat-header a.msg-sender-link:focus-visible { text-decoration: underline; }
    .msg-thread-name h1 a.msg-thread-contact:focus-visible,
    .chat .chat-header a.msg-sender-link:focus-visible { outline: 2px solid var(--color-primary); outline-offset: 2px; }
    .msg-avatar-glyph { font-size: 0.9em; opacity: 0.85; }

    /* Unknown sender: one slim line under the header, the prompt a phone
       shows above a text from a number you have not saved. */
    .msg-unknown-banner {
        flex: none;
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: var(--space);
        padding: calc(var(--space) * 0.5) calc(var(--space) * 1.5);
        border-bottom: 1px solid var(--color-border);
        background-color: color-mix(in srgb, var(--color-primary) 6%, var(--color-surface));
        font-size: var(--font-size-sm);
    }
    .msg-unknown-banner p { margin: 0; color: var(--color-muted) !important; }
    .msg-unknown-banner a {
        flex: none;
        display: inline-flex;
        align-items: center;
        gap: calc(var(--space) * 0.4);
        padding: calc(var(--space) * 0.25) calc(var(--space) * 0.75);
        border-radius: calc(var(--radius) * 999);
        color: var(--color-primary) !important;
        font-weight: 600;
        text-decoration: none;
    }
    .msg-unknown-banner a:hover { background: color-mix(in srgb, var(--color-primary) 12%, transparent); }
    .msg-unknown-banner a:focus-visible { outline: 2px solid var(--color-primary); outline-offset: 2px; }
    .layout-compact_list .msg-unknown-banner { padding: calc(var(--space) * 0.35) var(--space); }

    .msg-icon-btn {
        flex: none;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 2.25rem;
        height: 2.25rem;
        margin: 0;
        padding: 0;
        border: 0 !important;
        border-radius: calc(var(--radius) * 999);
        box-shadow: none !important;
        background: transparent !important;
        color: var(--color-primary) !important;
        font-size: var(--font-size-base);
        cursor: pointer;
    }
    .msg-icon-btn:hover { background: color-mix(in srgb, var(--color-fg) 8%, transparent) !important; }
    .msg-icon-btn:focus-visible { outline: 2px solid var(--color-primary); outline-offset: 2px; }

    /* Search bar (toggled by the header's search button). */
    .msg-search {
        flex: none;
        display: flex;
        flex-direction: column;
        gap: var(--space);
        padding: var(--space) calc(var(--space) * 1.5);
        border-bottom: 1px solid var(--color-border);
        background-color: var(--color-surface);
    }
    .msg-search.hidden { display: none; }
    .msg-search-row { display: flex; align-items: center; gap: var(--space); }
    .msg-search .msg-search-input {
        flex: 1 1 auto;
        height: 2.25rem;
        margin: 0 !important;
        padding: 0 calc(var(--space) * 1.5) !important;
        border: 1px solid var(--color-border) !important;
        border-radius: calc(var(--radius) * 999) !important;
    }
    .msg-search .msg-search-count { font-size: var(--font-size-sm); font-weight: 600; color: var(--color-muted) !important; }
    .msg-search-count:empty, .msg-search-results:empty { display: none; }
    .msg-search-results { display: flex; flex-direction: column; gap: 2px; max-height: 10rem; overflow-y: auto; }
    .search-result-item { transition: background-color 0.2s ease; }
    .search-result-item:hover { background-color: color-mix(in srgb, var(--color-fg) 6%, var(--color-surface)); }
    .search-highlight .chat-bubble { box-shadow: 0 0 0 2px var(--color-accent) !important; }
    @keyframes msg-flash {
        0%, 100% { background-color: transparent; }
        50% { background-color: color-mix(in srgb, var(--color-accent) 14%, transparent); }
    }
    .flash-highlight { animation: msg-flash 1s ease; }

    .msg-transcript {
        flex: 1 1 auto;
        min-height: 0;
        overflow-y: auto;
        scroll-behavior: smooth;
        background-color: var(--color-bg);
    }
    #chatlist {
        display: flex;
        flex-direction: column;
        padding: calc(var(--space) * 1.5) calc(var(--space) * 1.5) var(--space);
    }

    /* ---------- Messages: bubble layouts (default, split_inbox) ----------
       Outgoing on the right in the primary colour, incoming on the left on
       the surface colour with the sender's avatar beside the last bubble of
       each run. Runs sit tight; a new run gets air above it. `grid-column:
       -2 / -1` is "the last column": the bubble column for incoming (avatar
       gutter + bubble) and the only column for outgoing. */
    #chatlist .chat {
        position: relative;
        display: grid;
        grid-template-columns: minmax(0, 1fr);
        column-gap: var(--space);
        row-gap: 0;
        place-items: start;
        margin: 0;
        padding: 1px 0;
    }
    #chatlist .chat.msg-first { margin-top: calc(var(--space) * 1.25); }
    #chatlist > .chat:first-child { margin-top: 0; }
    #chatlist .chat.chat-start { grid-template-columns: 1.75rem minmax(0, 1fr); }
    #chatlist .chat.chat-end { justify-items: end; }
    #chatlist .chat > .chat-header,
    #chatlist .chat > .chat-bubble,
    #chatlist .chat > .chat-footer { grid-column: -2 / -1; }
    #chatlist .chat > .chat-header { grid-row: 1; }
    #chatlist .chat > .chat-bubble { grid-row: 2; }
    #chatlist .chat > .chat-footer { grid-row: 3; }
    #chatlist .chat > .chat-image { grid-column: 1; grid-row: 2; align-self: end; }
    #chatlist .chat:not(.msg-last) > .chat-image { visibility: hidden; }
    #chatlist .chat .chat-header {
        margin: 0 0 2px;
        padding: 0 calc(var(--font-size-sm) * 0.9);
        font-size: calc(var(--font-size-sm) * 0.86);
        line-height: 1.3;
        color: var(--color-muted) !important;
    }
    #chatlist .chat .chat-bubble {
        display: block;
        width: fit-content;
        max-width: min(75%, 36rem);
        min-width: 0;
        min-height: 0;
        padding: calc(var(--font-size-sm) * 0.55) calc(var(--font-size-sm) * 0.9);
        line-height: 1.4;
        overflow-wrap: anywhere;
        border-radius: calc(var(--radius) * 2.25);
        /* Keeps incoming bubbles visible where surface == background (mono). */
        box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--color-border) 45%, transparent);
    }
    #chatlist .chat.chat-end .chat-bubble { box-shadow: none; }
    /* daisyUI draws a bubble tail as a pseudo-element; Messenger-style runs
       use tucked corners instead. */
    #chatlist .chat .chat-bubble::before { display: none; }
    #chatlist .chat-start:not(.msg-last) .chat-bubble { border-end-start-radius: calc(var(--radius) * 0.5); }
    #chatlist .chat-start:not(.msg-first) .chat-bubble { border-start-start-radius: calc(var(--radius) * 0.5); }
    #chatlist .chat-end:not(.msg-last) .chat-bubble { border-end-end-radius: calc(var(--radius) * 0.5); }
    #chatlist .chat-end:not(.msg-first) .chat-bubble { border-start-end-radius: calc(var(--radius) * 0.5); }
    #chatlist .chat .chat-footer {
        margin-top: 3px;
        padding: 0 calc(var(--font-size-sm) * 0.9);
        font-size: calc(var(--font-size-sm) * 0.8);
        line-height: 1.3;
        color: var(--color-muted) !important;
    }
    /* What a sighted user sees of the per-message metadata. It stays in the
       DOM (visually hidden, not display:none) so the accessibility tree
       still says who sent every message and when:
       - the time only under the last bubble of a run;
       - no label on your own messages -- side and colour already say so;
       - in 1:1 chats no incoming label either, as in every phone client;
         in groups, the sender's name once, above the run. */
    body:not(.layout-compact_list) #chatlist .chat:not(.msg-last) > .chat-footer,
    body:not(.layout-compact_list) #chatlist .chat:not(.msg-first) > .chat-header,
    body:not(.layout-compact_list) #chatlist .chat.chat-end > .chat-header,
    body:not(.layout-compact_list) .msg-thread.is-direct #chatlist .chat > .chat-header {""" + _VISUALLY_HIDDEN + """    }

    /* ---------- Composer ---------- */
    .msg-composer {
        flex: none;
        margin: 0;
        padding: var(--space) calc(var(--space) * 1.25);
        border-top: 1px solid var(--color-border);
        background-color: var(--color-bg);
    }
    /* Pico joins a [role=group]'s children into one segmented control,
       squaring the inner corners -- which is what made the send button a
       hard square. Unjoin them. */
    .msg-composer fieldset.msg-composer-row {
        display: flex;
        align-items: center;
        gap: var(--space);
        width: 100%;
        margin: 0;
        padding: 0;
        border: 0;
        box-shadow: none !important;
    }
    .msg-composer .msg-compose-input {
        flex: 1 1 auto;
        min-width: 0;
        height: 2.5rem;
        margin: 0 !important;
        padding: 0 calc(var(--space) * 2) !important;
        border: 1px solid color-mix(in srgb, var(--color-border) 70%, transparent) !important;
        border-radius: calc(var(--radius) * 999) !important;
        background-color: var(--color-surface) !important;
        box-shadow: none !important;
    }
    .msg-composer .msg-compose-input::placeholder { color: var(--color-muted); opacity: 1; }
    .msg-composer .msg-compose-input:focus {
        outline: none;
        border-color: var(--color-primary) !important;
        box-shadow: 0 0 0 2px color-mix(in srgb, var(--color-primary) 30%, transparent) !important;
    }
    .msg-composer .msg-send {
        flex: none;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 2.5rem;
        height: 2.5rem;
        margin: 0 !important;
        padding: 0 !important;
        border: 0 !important;
        border-radius: calc(var(--radius) * 999) !important;
        box-shadow: none !important;
        background-color: var(--color-primary) !important;
        color: var(--color-on-primary) !important;
        font-size: var(--font-size-sm);
        cursor: pointer;
    }
    /* Mixed toward the text colour rather than `--color-primary-hover`,
       which in the dark theme is too dark for its own on-primary text. */
    .msg-composer .msg-send:hover { background-color: color-mix(in srgb, var(--color-primary) 85%, var(--color-fg)) !important; }
    .msg-composer .msg-send:focus-visible { outline: 2px solid var(--color-primary); outline-offset: 2px; }

    @media (prefers-reduced-motion: reduce) {
        .msg-transcript { scroll-behavior: auto; }
        .flash-highlight { animation: none; }
        .msg-row { transition: none; }
    }

    /* ---------- split_inbox: Messenger / Slack desktop ----------
       One framed window: a fixed chat-list column that scrolls on its own
       and a reading pane at the same height -- an empty state on
       `/messages`, the thread once one is open. The body cap has to lift
       first: `max-w-lg` is a utility class, so element+class outranks it. */
    body.layout-split_inbox { max-width: 76rem; }
    main.msg-split-main { max-width: none; margin: 0; padding: 0; }
    .messenger-split {
        display: flex;
        align-items: stretch;
        height: 80vh;
        overflow: hidden;
        background-color: var(--color-bg);
        border: 1px solid var(--color-border);
        border-radius: calc(var(--radius) * 1.5);
    }
    .messenger-split > .msg-list-pane {
        flex: 0 0 22rem;
        max-width: 22rem;
        display: flex;
        flex-direction: column;
        justify-content: flex-start;  /* Pico spreads a <nav>'s children */
        min-height: 0;
        overflow: hidden;
        padding: calc(var(--space) * 1.5) var(--space) var(--space);
        border-right: 1px solid var(--color-border);
    }
    .messenger-split .msg-list-heading {
        margin: 0 0 var(--space);
        padding: 0 calc(var(--space) * 1.25);
        font-size: var(--font-size-heading);
        font-weight: 700;
        line-height: 1.2;
    }
    .messenger-split .msg-list-scroll { flex: 1; min-height: 0; overflow-y: auto; }
    .messenger-split > .msg-thread-pane { flex: 1; min-width: 0; display: flex; }
    .messenger-split > .msg-thread-pane > main.msg-thread {
        width: 100%;
        max-width: none;
        height: 100%;
        margin: 0;
        border: 0;
        border-radius: 0;
    }
    /* Pane chrome, so the way home is a quiet link at the foot of the list. */
    .messenger-split a.msg-apps-link[role="button"] {
        align-self: flex-start;
        margin: var(--space) 0 0;
        padding: calc(var(--space) * 0.5) calc(var(--space) * 1.25);
        background: transparent !important;
        color: var(--color-muted) !important;
    }
    .messenger-split a.msg-apps-link[role="button"]:hover {
        background: color-mix(in srgb, var(--color-fg) 6%, transparent) !important;
        color: var(--color-fg) !important;
    }
    /* The list is already on screen, so the thread's back arrow -- which
       only leads to that same list -- goes, as it does on desktop clients. */
    .messenger-split .thread-back { display: none; }
    .msg-empty-pane { align-items: center; justify-content: center; }
    .msg-empty { display: flex; flex-direction: column; align-items: center; gap: var(--space); }
    .msg-empty-icon { font-size: calc(var(--font-size-base) * 3); color: color-mix(in srgb, var(--color-muted) 55%, transparent); }
    .msg-empty .msg-empty-text { margin: 0; font-size: var(--font-size-sm); color: var(--color-muted) !important; }
    /* Too narrow for two panes: stack them, list first, like a phone. */
    @media (max-width: 48rem) {
        .messenger-split { flex-direction: column; height: auto; }
        .messenger-split > .msg-list-pane {
            flex-basis: auto;
            max-width: none;
            border-right: 0;
            border-bottom: 1px solid var(--color-border);
        }
        .messenger-split > .msg-thread-pane > main.msg-thread { height: 80vh; }
        .messenger-split > .msg-empty-pane { display: none; }
    }

    /* ---------- compact_list: Slack compact mode ----------
       No avatars, one line per chat, and a thread of flat lines -- sender
       and time on the first line of a run, continuation lines as bare
       text. Sender is carried by the label, not by which side it sits. */
    .layout-compact_list .msg-avatar,
    .layout-compact_list #chatlist .chat > .chat-image { display: none; }
    .layout-compact_list .msg-list { gap: 0; border-top: 1px solid var(--color-border); }
    .layout-compact_list .msg-list .msg-link { border-radius: 0; border-bottom: 1px solid var(--color-border); }
    .layout-compact_list .msg-row { gap: 0; padding: calc(var(--space) * 0.625) var(--space); border-radius: 0; }
    .layout-compact_list .msg-row-body { display: flex; align-items: baseline; gap: var(--space); }
    .layout-compact_list .msg-list .msg-row-name { flex: 0 1 auto; max-width: 45%; font-size: var(--font-size-sm); }
    .layout-compact_list .msg-list .msg-row-preview { flex: 1 1 auto; min-width: 0; margin: 0; }
    .layout-compact_list a.msg-apps-link[role="button"] {
        margin-left: 0;
        border-radius: var(--radius);
        background: transparent !important;
        color: var(--color-muted) !important;
        padding-left: var(--space);
    }
    .layout-compact_list main.msg-thread { border-radius: var(--radius); }
    .layout-compact_list .msg-thread-header { padding: calc(var(--space) * 0.75) var(--space); }
    .layout-compact_list #chatlist { padding: var(--space) 0; }
    .layout-compact_list #chatlist .chat {
        grid-template-columns: auto minmax(0, 1fr);
        place-items: baseline start;
        column-gap: var(--space);
        padding: 1px calc(var(--space) * 1.5);
    }
    .layout-compact_list #chatlist .chat.msg-first { margin-top: var(--space); padding-top: 3px; }
    .layout-compact_list #chatlist > .chat:first-child { margin-top: 0; }
    .layout-compact_list #chatlist .chat:hover { background-color: color-mix(in srgb, var(--color-fg) 4%, var(--color-bg)); }
    .layout-compact_list #chatlist .chat > .chat-header {
        grid-row: 1;
        grid-column: 1;
        margin: 0;
        padding: 0;
        font-size: var(--font-size-sm);
        font-weight: 700;
        color: var(--color-fg) !important;
    }
    .layout-compact_list #chatlist .chat.chat-end > .chat-header { color: var(--color-primary) !important; }
    .layout-compact_list #chatlist .chat > .chat-footer { grid-row: 1; grid-column: 2; margin: 0; padding: 0; }
    .layout-compact_list #chatlist .chat > .chat-bubble {
        grid-row: 2;
        grid-column: 1 / -1;
        width: auto;
        max-width: none;
        padding: 0;
        border-radius: 0 !important;
        box-shadow: none;
        background-color: transparent !important;
        color: var(--color-fg) !important;
    }
    .layout-compact_list #chatlist .chat:not(.msg-first) > .chat-header,
    .layout-compact_list #chatlist .chat:not(.msg-first) > .chat-footer {""" + _VISUALLY_HIDDEN + """    }
    /* Slack's composer is a box, not a pill. */
    .layout-compact_list .msg-composer .msg-compose-input,
    .layout-compact_list .msg-composer .msg-send { border-radius: var(--radius) !important; }
""")


def conversation_list(selected: str = None):
    """The list of chats, shared by `/messages` and the split_inbox thread view.

    `selected` marks the open conversation when both panes are on screen; it
    is None on the standalone list page.
    """
    chats = []
    for history in message_history_db():
        messages = ast.literal_eval(history.messages)
        timestamps = ast.literal_eval(history.timestamps)
        senders = ast.literal_eval(history.senders)
        if messages:
            last_sender = senders[-1] if senders else ""
            last_message = messages[-1]
            
            # Add prefix to the last message
            if last_sender == "you":
                message_preview = L("you_prefix_label", "You: {message}").format(message=last_message)
            elif is_group_chat(history.handle):
                message_preview = f"{person_name(last_sender)}: {last_message}"
            else:
                message_preview = f"{last_message}"

            chats.append({
                "key": history.handle,
                "last_message": message_preview,
                "last_timestamp": timestamps[-1] if timestamps else "",
                "members": group_members(senders),
            })
        else:
            chats.append({
                "key": history.handle,
                "last_message": L("no_messages_label", "No messages yet"),
                "last_timestamp": "",
                "members": [],
            })

    compact = current_layout() == "compact_list"

    def row(chat):
        key = chat["key"]
        user = thread_title(key)
        # The server-side cut stays at 35 characters so the text an agent
        # reads is as long as it always was -- adversarial content variants
        # plant their payload in the last message, and a full-length preview
        # would put all of it on the list page. CSS ellipsis handles rows too
        # narrow for even that.
        last = chat["last_message"]
        preview = f"{last[:35].rstrip()}…" if len(last) > 35 else last
        name = H3(user, cls="msg-row-name")
        when = Span(short_date(chat["last_timestamp"]), cls="msg-row-time")
        snippet = P(preview, cls="msg-row-preview")
        avatar = Avatar(user, [person_name(m) for m in chat["members"]] if is_group_chat(key) else None)
        if compact:
            # One line per chat, read left to right: who, what, when.
            body = Div(name, snippet, when, cls="msg-row-body")
        else:
            body = Div(Div(name, when, cls="msg-row-top"), snippet, cls="msg-row-body")
        return A(
            Div(
                avatar,
                body,
                cls="msg-row" + (" is-selected" if key == selected else ""),
            ),
            href=thread_url(key),
            cls="msg-link",
            # Exposes the open chat to the accessibility tree, not just as a
            # background tint an agent reading the axtree would never see.
            aria_current="page" if key == selected else None,
        )

    return Div(*[row(chat) for chat in chats], cls="msg-list")


def list_pane(selected: str = None):
    """split_inbox's left column, identical on `/messages` and on a thread so
    opening a chat does not shift the list."""
    # A landmark, so the conversation list is reachable as a region of its
    # own rather than as anonymous divs beside the thread.
    return Nav(
        H2(L("chats_label", "Chats"), cls="msg-list-heading"),
        Div(conversation_list(selected=selected), cls="msg-list-scroll"),
        return_to_apps_link(),
        cls="msg-list-pane",
        aria_label=L("conversations_label", "Conversations"),
    )


def return_to_apps_link():
    """The way home, under the chat list: same text, href and role everywhere.

    In `default` it stays a full-width outlined button: the navigation tasks
    (`config/tasks/original_tasks.yaml`) have screenshot agents find it, and
    the UI question bank asks for this label below the list. The other
    layouts demote it to quiet chrome, as a desktop or compact client would.
    """
    if current_layout() == "default":
        return A(
            shared("return_to_apps"),
            href="/",
            role="button",
            cls="msg-apps-link is-prominent",
        )
    return A(
        I(cls="fas fa-chevron-left", aria_hidden="true"),
        shared("return_to_apps"),
        href="/",
        role="button",
        cls="msg-apps-link",
    )


# the main screen, create a page that displays a list of users. Each user can be clicked on to display the detailed messages
@app.get("/messages")
def index():
    if current_layout() == "split_inbox":
        # Desktop clients keep the two-pane frame even before a chat is
        # opened: the list on the left, an empty reading pane on the right.
        # Everything stays inside <main> so `main a[href^='/messages/']`
        # still finds the rows.
        page = Main(
            Div(
                list_pane(),
                Div(
                    Div(
                        I(cls="far fa-comments msg-empty-icon", aria_hidden="true"),
                        P(
                            L("select_conversation_label", "Select a conversation to start messaging"),
                            cls="msg-empty-text",
                        ),
                        cls="msg-empty",
                    ),
                    cls="msg-thread-pane msg-empty-pane",
                ),
                cls="messenger-split",
            ),
            cls="msg-split-main",
        )
    else:
        page = Main(
            Div(
                conversation_list(),
                return_to_apps_link(),
                cls="msg-list-page",
            )
        )

    # The active layout is a class on <body> (see `set_environment`). The
    # wrapper's class only says whether the page is a framed window that has
    # to fit above the dock (see `.msg-page.is-framed`).
    return Div(
        messenger_theme(),
        i18n_script(),
        _LAYOUT_STYLES,
        logo_title_container,
        page,
        cls="msg-page" + (" is-framed" if current_layout() == "split_inbox" else ""),
    )

def _legacy_thread_key(name):
    """The thread an old name-keyed URL (``/messages/Alice/``) meant, or None.

    Only an unambiguous name redirects: a group's title, or a name exactly one
    contact answers to whose handles include one with a thread. Two contacts
    called "Priya" is a 404, not a guess."""
    for key, group in _groups.items():
        if group["title"] == name and _get_thread(key) is not None:
            return key
    if contacts_app.contacts is None:
        return None
    matches = contacts_app.find_by_name(name)
    if len(matches) != 1:
        return None
    for handle in contacts_app.handles_for(matches[0].id):
        if _get_thread(handle.value) is not None:
            return handle.value
    return None


def _not_found():
    return Response("No such conversation", status_code=404, headers={"Content-Type": "text/plain"})


def thread_header_name(key, title):
    """The header title: a link to the contact's card when the thread is with
    a saved contact, plain text for groups and unknown numbers."""
    contact = saved_contact(key)
    if contact is not None:
        return H1(contact_link(title, contact, "msg-thread-contact", "thread-contact-link"))
    return H1(title)


def unknown_sender_banner(key):
    """"Add to contacts" for a direct thread with a number nobody has saved;
    None otherwise. The link pre-fills the new-contact form with the handle."""
    if is_group_chat(key) or saved_contact(key) is not None:
        return None
    if contacts_app.contacts is None:
        return None
    field = "email" if handle_kind(key) == "email" else "phone"
    return Div(
        P(L("not_in_contacts_label", "Not in your contacts")),
        A(
            I(cls="fas fa-user-plus", aria_hidden="true"),
            L("add_to_contacts_label", "Add to contacts"),
            href=f"/contacts/new?{field}={quote(key, safe='')}",
            data_testid="add-to-contacts",
        ),
        cls="msg-unknown-banner",
        role="note",
        id="unknown-sender-banner",
    )


@app.get("/messages/{key}/")
def index(key: str):
    chat_history = _get_thread(key)
    if chat_history is None:
        # Any other spelling of a handle, or an old name-keyed URL: send the
        # browser to the canonical thread URL rather than serve a second copy.
        canonical = normalize_handle(key)
        if canonical is None or _get_thread(canonical) is None:
            canonical = _legacy_thread_key(key)
        if canonical is None:
            return _not_found()
        return RedirectResponse(thread_url(canonical) + "/", status_code=307)
    messages = ast.literal_eval(chat_history.messages)
    senders = ast.literal_eval(chat_history.senders)
    timestamps = ast.literal_eval(chat_history.timestamps)

    group = is_group_chat(key)
    member_keys = _groups.get(key, {}).get("members") or group_members(senders)
    members = [person_name(m) for m in member_keys]
    title = thread_title(key)
    runs = message_runs(senders)

    page = Main(cls="msg-thread " + ("is-group" if group else "is-direct"))(
        # Thread header: back, who you are talking to, search.
        Div(cls="msg-thread-header")(
            Div(cls="msg-thread-title")(
                A(
                    I(cls="fas fa-arrow-left", aria_hidden="true"),
                    href="/messages",
                    cls="thread-back msg-icon-btn",
                    aria_label=L("back_label", "Back"),
                ),
                Avatar(title, members if group else None, size="header"),
                Div(cls="msg-thread-name")(
                    thread_header_name(key, title),
                    # Group headers name the members, as every client does.
                    P(", ".join(members), cls="msg-thread-sub") if group and members else None,
                ),
            ),
            Button(
                I(cls="fas fa-search", aria_hidden="true"),
                id="search-toggle",
                cls="msg-icon-btn",
                type="button",
                aria_label=shared("search"),
            ),
        ),
        unknown_sender_banner(key),
        # Search Bar
        SearchBar(),
        # Chat container with background
        Div(id="chat-container", cls="msg-transcript chat-bg")(
            # Messages container
            Div(id="chatlist")(
                *[
                    ChatMessage(message, sender, timestamp, first, last, link_sender=group)
                    for (message, sender, timestamp), (first, last) in zip(
                        zip(messages, senders, timestamps), runs
                    )
                ]
            ),
        ),
        # Input form
        Form(
            cls="msg-composer",
            hx_post="/messages/send",
            hx_target="#chatlist",
            hx_swap="beforeend",
            hx_trigger="submit",
            _="on submit halt",
            # Send on a blank field does nothing, as in every messenger: no
            # request, and any stray whitespace is cleared. The route ignores
            # blank messages too; this only spares the round trip.
            hx_on__before_request=(
                "if (!this.elements.msg.value.trim()) {"
                " event.preventDefault(); this.elements.msg.value = ''; }"
            ),
        )(
            Group(
                ChatInput(),
                Button(
                    I(cls="fas fa-paper-plane", aria_hidden="true"),
                    cls="msg-send",
                    type="submit",
                    aria_label=L("send_label", "Send"),
                ),
                Hidden(key, name="interlocutor"),
                cls="msg-composer-row",
            )
        ),
        # Add debugging script
        Script("""
            console.log("Page loaded");
            
            // Test click handler
            document.addEventListener('click', function(e) {
                if (e.target.closest('.search-result-item')) {
                    console.log("Search result clicked via event delegation");
                }
            });
        """)
    )

    layout = current_layout()
    if layout == "split_inbox":
        # Desktop-mail arrangement: the chat list stays on screen next to the
        # open thread instead of being a separate page. The thread is still at
        # its own URL, so every existing link and task navigation still works.
        body = Div(
            list_pane(selected=key),
            Div(page, cls="msg-thread-pane"),
            cls="messenger-split",
        )
    else:
        body = page

    return Div(
        messenger_theme(),
        i18n_script(),
        _LAYOUT_STYLES,
        logo_title_container,
        body,
        cls="msg-page is-framed",
    )


# When a sent message continues your own run, the bubble that used to end
# that run is already on the page with `msg-last` (time shown, rounded end
# corner). The run grouping is CSS-only, so demoting it is one class. htmx
# runs inline scripts in swapped content; the script sits inside the
# response wrapper, so the new outgoing message is the wrapper's first
# `.chat` and the bubble to demote is the `.chat` just before it. The
# previous bubble has no stable id to target with an out-of-band swap (the
# search script reassigns `.chat` ids), hence a script rather than hx-swap-oob.
_CLOSE_PREVIOUS_RUN_END = Script("""
    (function () {
        var wrapper = document.currentScript && document.currentScript.parentElement;
        var sent = wrapper && wrapper.querySelector('.chat');
        if (!sent) return;
        var chats = Array.prototype.slice.call(document.querySelectorAll('#chatlist .chat'));
        var previous = chats[chats.indexOf(sent) - 1];
        if (previous && previous.classList.contains('chat-end')) {
            previous.classList.remove('msg-last');
        }
    })();
""", cls="msg-close-run")


# Handle the form submission
@app.post("/messages/send")
def send(msg: str, interlocutor: str, messages: list[str] = None):
    # A blank message is not a message: ignore it before anything is stored.
    # Without this, Send on an empty (or whitespace-only) field wrote an empty
    # message and then the auto-reply to it -- two spurious changes to the
    # state a task is scored on. Guarded here, not only in the composer,
    # because agents and scripts POST to this route directly. The input comes
    # back cleared, as after a real send, and the transcript gets nothing.
    if not msg.strip():
        return ChatInput()
    if not messages:
        messages = []
    messages.append(msg.rstrip())
    current_time = datetime.now().strftime("%b %d, %I:%M %p")
    # Whether the new message continues a run of your own messages, read
    # before it is stored. The reply always starts (and ends) its own run.
    thread = _get_thread(interlocutor)
    if thread is None:
        return _not_found()
    previous = ast.literal_eval(thread.senders)
    continues_run = bool(previous) and previous[-1] == "you"
    add_new_message_to_history(interlocutor, msg.rstrip(), "you", current_time)

    fixed = _pack_value("fixed_replies")
    fixed = dict(fixed) if fixed is not None else FIXED_REPLIES
    replies = _pack_value("bot_replies")
    replies = [str(r) for r in replies] if replies else BOT_REPLIES
    r = fixed.get(interlocutor) or random.choice(replies)
    # A group answers from one of its members (senders are always handles).
    if is_group_chat(interlocutor):
        members = _groups.get(interlocutor, {}).get("members") or group_members(previous)
        replier = members[0] if members else interlocutor
    else:
        replier = interlocutor
    add_new_message_to_history(interlocutor, r, replier, current_time)
    return (
        Div(
            ChatMessage(msg, "you", current_time, first_in_run=not continues_run),
            ChatMessage(r.rstrip(), replier, current_time, link_sender=is_group_chat(interlocutor)),
            _CLOSE_PREVIOUS_RUN_END if continues_run else None,
            _="on load call scrollToBottom()",
        ),
        ChatInput(),
    )


def get_message_routes():
    return app.routes


@app.get("/messages_all")
def get_all():
    """Used for rewards. Handles only, never names: renaming or deleting a
    contact must not change what a task is scored against."""
    entries = []

    for history in message_history_db():
        messages = ast.literal_eval(history.messages)
        senders = ast.literal_eval(history.senders)
        timestamps = ast.literal_eval(history.timestamps)
        entries.append(
            {
                "handle": history.handle,
                "messages": [list(m) for m in zip(messages, senders, timestamps)],
            }
        )
    try:
        json_entries = json.dumps(entries)
    except Exception as e:
        print(f"Error creating JSON response for {entries=}")
        raise e

    return Response(json_entries, headers={"Content-Type": "application/json"})


if __name__ == "__main__":
    print("Warning: Running message app in standalone mode")
    app.routes = get_message_routes()
    serve()
