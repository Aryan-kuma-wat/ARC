# Basic browser workflows (W8 / M12)

Status: design for M12. Baseline `main` at `6d17933` (M11 file actions).
Labels: **[F]** checked in the repo, **[E]** estimate or assumption, **[D]** owner decision.

ARC opens addresses. It does not read or control pages: no DOM access, no clicks, no form filling.

## 1. What it does

| Command | Action | Opens |
|---|---|---|
| "open github.com", "go to https://docs.python.org/3/" | `WebOpen` | the address as typed |
| "open gmail", "open my portfolio" | `WebOpen` | the address behind a known or saved name |
| "search the web for rust ownership" | `WebSearch` | the default search engine |
| "search Bing for X", "look up X on Google", "google X" | `WebSearch` | the named search engine |

Both actions use the existing pipeline: `Planner` -> `PlanValidator` -> `ExecutionEngine` Phase 1 -> M10 prompt ->
revalidation -> Phase 2 -> observer -> verifier. They share `BaseWebAction`, so there is one set of checks, one seal and
one dispatch call (`Executor.execute_website`). They can be steps in a chain with apps, windows and files.

## 2. Web search

- **The address comes from a fixed table.** `WebResolver.SEARCH_ENGINES` holds one `https` prefix each for DuckDuckGo,
  Google and Bing, and the text is added percent-encoded. Only letters, digits, `_ . - ~`, `%` and `+` can appear after
  the prefix, so the text cannot change the scheme, host, path or parameters.
- **Refused text:** control characters, characters that cannot be encoded, an address over 2,000 characters (the prompt
  could not show it), and on DuckDuckGo any `!` or `\`, which can forward the search to another site.
  Google and Bing accept them.
- **The prompt** shows the search engine, the search text, the site, the full address and the browser.
- **Default engine [D]:** DuckDuckGo. `ARC_SEARCH_ENGINE` changes it to `google` or `bing`. Any other value stops searches
  instead of falling back.
- **YouTube (M40)** is searched only when the user names it ("search youtube for cats", "search cats on youtube"). It
  cannot be the default. The address is `https://www.youtube.com/results?search_query=`, with the same rules for the text.
- **Only the user's own words are sent.** `WEB_SEARCH` has no `PLANNER_GOAL_SPECS` entry, and `ArcEngine` rejects a
  proposal that contains it from any reasoner. A model could otherwise put a file name or window title in a search.
  **M45:** a plan for a whole goal can hold a search. That model sees no file name or window title, and the user must
  approve the exact text ([PLANNER_DESIGN.md](PLANNER_DESIGN.md#14-whole-goals-m45)).
- **"find X online" (M9.2.2)** is a web search too, but "find" is also how people ask for their own things. So it is
  refused when X starts with "my" or "our", is a file name, or is about a file, folder or document.
- **"search for X" alone is not a web search.** It could mean the user's own files. "Look up that file online" is refused
  for the same reason.
- **Quotes.** "search the web for cats and dogs" could be one step or two, so ARC refuses it and suggests double quotes.
  Text in balanced double quotes is never split into steps.

## 3. Saved sites

ARC does **not** read the browser's bookmarks **[D]**. The user keeps a short list of their own:

```
sites
sites add portfolio https://example.com/me
sites remove portfolio
```

- The list is `saved_sites.json` in ARC's settings folder. `arc.py` handles the command before the engine, so no plan and
  no model output can change it.
- Opening a saved site goes through the same checks. "open <name>" opens it without a question (owner decision,
  2026-12-24), and ARC prints the real address as it opens. Someone who can change `saved_sites.json` can therefore
  change where a name leads without ARC asking.
- Built-in site names win over saved ones, and the names of apps are refused.
- Each entry is checked again when the list is loaded. If one is invalid, no saved site is used, the problem is
  reported, and the file is not overwritten.

## 4. Fixed on the way

Found on `main` while testing addresses:

- Paths were changed to lower case, which broke links such as `https://youtu.be/dQw4w9WgXcQ`.
- Addresses that end in `/`, `-`, `_` or `=` were refused as malformed.
- "open gmail", "open discord" and "open stackoverflow" failed although `WebResolver` knows them. "open google chrome"
  was read as a website.
- ARC opened Edge even when another supported browser was the Windows default. The default now comes first.
  `ARC_BROWSER` still wins over both.

## 5. Threats

| Threat | What stops it |
|---|---|
| Search text that leads to another site | Fixed prefixes, percent-encoding, no DuckDuckGo forwarding commands |
| `javascript:`, `file:` and other schemes | `WebResolver`, action validation and `Executor` each allow only `http` and `https` |
| Disguised hosts (`google.com@evil.example`) | Refused by `WebResolver`; the prompt shows the real host |
| Address, text, engine or browser changed after the prompt | Constructed values, seal and M10 plan comparison |
| Forged or subclassed actions | Exact type check in `ExecutionEngine` |
| Model output that sends private text to a website | Search goals from any reasoner are rejected. A whole goal (M45) can hold one, shown in full before the question |
| Tampered list of saved sites | Entries checked on load, built-in names win, prompt shows the address |

`tests/test_web_actions.py` covers each row. `tests_live/` checks on a real Windows desktop that the browser asks for
exactly the approved address and that the next step of a chain still runs.

## 6. Limits

- **PARTIAL is the best result.** ARC sees that a browser started, not which page it shows **[F]**. A browser that was
  already running and shows no new process gives NOT_VERIFIED, which stops a chain.
- An address typed or pasted as "open <address>" opens without a question when `WebResolver.exact_address` is sure it is
  a website. IP addresses, `xn--` names, look-alike letters, unusual endings without `https://` and names that are also
  a file still ask.
- A website can redirect after it opens. ARC approves the address, not the page.
- The search engine sees the search text, and the browser may keep it in its history.
- Search text without quotes cannot contain "and" or "then" as a word, and no search text can contain a comma,
  `;`, `|`, `<` or `>`.
- Searches always use the default browser. "open X in chrome" works for websites only.
- Another program running as the same user can change `saved_sites.json`. The prompt is the check against that.
