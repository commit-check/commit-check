# demo.tape — regenerate from the repository root with:
#
#   vhs assets/demo.tape && python assets/demo_frame.py demo-raw.gif assets/demo.gif
#   rm demo-raw.gif
#
# Needs vhs (https://github.com/charmbracelet/vhs), zsh, the JetBrains Mono
# font, Pillow, and commit-check on PATH (`pip install -e .` records the output
# of this checkout).
#
# Everything runs inside a throwaway repository made in the hidden block
# below, so recording never touches the repository you run it from.

Output demo-raw.gif

Set Shell "zsh"
Set FontFamily "JetBrains Mono"
# The README shows the GIF about 840 px wide, so this reads as 16 px there.
Set FontSize 28
Set LineHeight 1.05
# 80 columns: the longest line the demo prints (the CC001 suggestion) fits
# without wrapping. The height fits every line, so nothing scrolls away.
Set Width 1464
Set Height 744
# The palette of commit-check.com's terminal demos (docs/stylesheets/landing.css:
# .cc-term and the .cc-t-* colors), so the README and the site show one
# terminal.
Set Theme { "name": "Commit Check", "background": "#0f1d28", "foreground": "#d6e1e8", "cursor": "#2c9ccd", "selection": "#22323f", "black": "#13212c", "red": "#ff7a6e", "green": "#4fc98b", "yellow": "#f2b866", "blue": "#2c9ccd", "magenta": "#c3a6f0", "cyan": "#7fc6e6", "white": "#d6e1e8", "brightBlack": "#8fa3b1", "brightRed": "#ff7a6e", "brightGreen": "#4fc98b", "brightYellow": "#f2b866", "brightBlue": "#7fc6e6", "brightMagenta": "#c3a6f0", "brightCyan": "#7fc6e6", "brightWhite": "#ffffff" }
Set WindowBar Colorful
# demo_frame.py writes the title into this bar.
Set WindowBarSize 48
Set Padding 32
Set TypingSpeed 45ms

# Show what iTerm2, VS Code, Ghostty and other terminals with links show: rule
# IDs and specification names are links instead of spelled-out addresses. Keep
# this below the settings, because vhs ignores every Set that follows it.
Env FORCE_HYPERLINK "1"

Hide
# ${DEMO_REPO:?} rather than a bare cd: when a command substitution produces
# nothing, zsh reads `cd $(...)` as plain `cd` and goes to $HOME, so a failing
# mktemp would set up the demo in a maintainer's home directory. The guard
# aborts the chain instead.
Type "DEMO_REPO=$(mktemp -d) && cd ${DEMO_REPO:?} && git init -q -b feature/login-page . && git config user.name 'Dev' && git config user.email 'dev@corp.io'"
Enter
# The project's policy: Conventional Commits with a short list of types (which
# also keeps the suggestion line short), and AI help disclosed in a trailer.
# The caption under the GIF in the README names these settings, because the AI
# rules are off by default: change both together.
Type `printf '[commit]\nallow_commit_types = ["feat", "fix"]\nai_attribution = "disclose"\nai_disclosure_trailers = ["Assisted-by"]\n' > cchk.toml && touch login.html`
Enter
# Commit Check called straight from the commit-msg hook: check the message and
# the branch, and correct what has a mechanical fix. pre-commit runs the same
# checks, but prints its own Passed/Failed line above them and hides the "fixed
# the commit message" line of a hook that passes.
Type `printf '#!/bin/sh\nexec commit-check --fix --message "$1" --branch\n' > .git/hooks/commit-msg && chmod +x .git/hooks/commit-msg`
Enter
# The initial commit is made before the hook can see it.
Type "git add . && git commit -q --no-verify -m 'chore: add commit-check config' && echo '<form>' > login.html && git add login.html"
Enter
Type "export PS1='%B%F{cyan}❯%f%b '"
Enter
Type "clear"
Enter
Sleep 1s

# --- A commit that breaks both parts of the policy ---
# Typed while hidden, so the recording opens on the rejection rather than on
# an empty prompt: the first frame is all a reader sees when the GIF is paused
# (GitHub pauses animated images for readers who ask for reduced motion) or
# has not finished loading.
Type `git commit -m "Add login page" -m "Generated with Claude Code"`
Enter
Sleep 2s
Show
Sleep 4500ms

# --- The disclosure the hook suggested, and a message with a mechanical slip
#     (no colon): the hook corrects it and the commit goes through ---
Type `git commit -m "feat add login page" -m "Assisted-by: Claude Code"`
Sleep 400ms
Enter
Sleep 6s

Hide
# Leave no throwaway repository behind. The same guard applies: an unset or
# empty DEMO_REPO aborts rather than handing rm -rf a bare path.
Type "cd / && rm -rf ${DEMO_REPO:?}"
Enter
Show
