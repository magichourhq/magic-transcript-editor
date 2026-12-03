# Browser selected by the offline installer

The installer now retains its verified browser executable in the installed
launcher. An explicit `--browser /path/to/browser` is used when the application
starts, including paths containing spaces or quotes. Detected browser commands
also become an absolute executable path in the launcher and installation
receipt. The installer checks availability without opening any browser.

```sh
./magic-transcript-editor-linux-aarch64/app/install.sh \
  --prefix "$PWD/magic-transcript-editor-installed" \
  --browser "/absolute/path/Browser's local executable"

./magic-transcript-editor-installed/magic-transcript-editor
```

The browser option accepts one executable path or command, without embedded
arguments. Startup resolves it through the executable search path and refuses
a missing or non-executable selection before creating application data or a
server. It preserves a symlink's executable name, which is necessary for
dispatchers such as `/snap/bin/chromium`. It does not replace that name with
the symlink target.

The launcher quotes each path as one literal shell argument. The application
then passes the selected browser and loopback URL directly to
`webbrowser.BackgroundBrowser([executable, "%s"])`. The inspected Python 3.12
implementation uses a subprocess argument list with no shell. Spaces, quotes,
semicolons and dollar expressions in paths or URLs remain literal arguments.

`--no-browser` remains authoritative, even if the stored browser path has since
disappeared. The server prints its local URL and leaves opening it to the user:

```sh
./magic-transcript-editor-installed/magic-transcript-editor --no-browser
```

Without an explicit executable, running the source application preserves its
normal default-browser behavior. If an explicitly selected browser cannot
start, the app prints the local manual URL and keeps the editor available. It
does not silently launch another browser.

## Bounded verification

Thirteen checks pass in `tests/test_installed_browser.py`. They invoke real,
harmless temporary executables to capture their exact arguments, including a
symlink dispatch name, a path containing quotes and shell characters, a URL
containing spaces and shell characters, and the actual generated launcher.
The startup integration invokes the selected dummy browser while the server
and signal registration are stubbed. Other checks cover missing/non-executable
refusal, command lookup, failure without default fallback, unchanged default
behavior and the authoritative `--no-browser` path.

`evidence/installed-browser-selection/receipt.json` preserves exact argv results,
source hashes, standard-library provenance and cleanup. Its SHA-256 is
`4596a63be21a1a04e51c4f608c68864deb7da13b34ba011780c08721af623233`.
The dummy child processes exited and were waited to completion. Temporary
executable directories were removed; the canonical interview project stayed
unchanged. No shared browser, graphical display, server socket, model copy or
process signal was used.

```sh
python3 -B -m unittest discover -s tests -p test_installed_browser.py -v
sh -n install.sh
```

These are explicit selection and launcher checks. They do not replace the
separate final archive installation or an actual graphical browser workflow.
The scheduled full offline install must bind its own final installer/server
hashes and actual native workflow receipts.
