# text-tube

A small local CLI script that fetches YouTube video transcripts as plain text (without timestamps), copies them to your clipboard, and saves them to disk.

Everything runs locally with no web server, GUI, or external API keys.

## Requirements

- Python 3.10+
- On Linux, a clipboard utility supported by `pyperclip`:
  - Wayland: `wl-clipboard` (`wl-copy` / `wl-paste`)
  - X11: `xclip` or `xsel`

## Setup

Create a virtual environment and install dependencies:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### Running from anywhere (optional)

Add a shell alias to `~/.bashrc` (or `~/.zshrc`):

```bash
alias text-tube='/path/to/text-tube/.venv/bin/python /path/to/text-tube/text_tube.py'
```

Or create an executable wrapper in `~/.local/bin/text-tube`:

```bash
cat <<'EOF' > ~/.local/bin/text-tube
#!/usr/bin/env bash
exec /path/to/text-tube/.venv/bin/python /path/to/text-tube/text_tube.py "$@"
EOF
chmod +x ~/.local/bin/text-tube
```

Replace `/path/to/text-tube` with the directory where you cloned or placed this project.

## Usage

### Single-shot mode

Pass any YouTube URL (`youtube.com/watch?v=...`, `youtu.be/...`, `/shorts/...`, `/embed/...`, `/live/...`) or a raw 11-character video ID:

```bash
# Fetch, copy to clipboard, and save to transcripts/
.venv/bin/python text_tube.py "https://youtu.be/jNQXAC9IVRw"

# Split into readable paragraphs
.venv/bin/python text_tube.py "https://youtu.be/aircAruvnKk" --chunks

# Copy to clipboard without saving a file
.venv/bin/python text_tube.py jNQXAC9IVRw --no-save

# Save to a custom directory
.venv/bin/python text_tube.py jNQXAC9IVRw --output-dir ~/notes/transcripts
```

### Options

| Flag | Description |
| --- | --- |
| `-c`, `--chunks`, `--paragraphs` | Break transcript into readable paragraphs instead of a single block of text |
| `-s`, `--save` | Save transcript to disk (default) |
| `--no-save` | Copy to clipboard only; skip saving to disk |
| `-o`, `--output-dir PATH` | Root folder for saved files (default: `./transcripts`) |
| `-i`, `--interactive` | Start interactive prompt mode |

### Interactive mode

Run the script with no URL (or with `-i`) to paste multiple videos in one session:

```bash
.venv/bin/python text_tube.py
.venv/bin/python text_tube.py --chunks
```

Commands available at the `text-tube>` prompt:

- `<url or id>` — fetch, copy, and save (respects current toggles)
- `<url or id> -c` / `--no-chunks` — override chunking for a single video
- `<url or id> --no-save` / `-s` — override file saving for a single video
- `chunks` — toggle paragraph chunking on or off
- `save` — toggle automatic file saving on or off
- `help` — list commands
- `quit` (or `Ctrl+C` / `Ctrl+D`) — exit

## Saved files

By default, transcripts are saved under `transcripts/` inside the project directory, grouped by channel name and named using the video title (fetched from YouTube's oEmbed endpoint) and video ID:

```text
transcripts/
└── jawed/
    └── Me at the zoo [jNQXAC9IVRw].txt
```

If metadata lookup fails, files fall back to `transcripts/Uncategorized/text-tube-<video-id>.txt`. The `transcripts/` folder is listed in `.gitignore`.

## How paragraph chunking works

When `-c` / `--chunks` is enabled, the script uses the underlying caption timing and text structure locally (without any LLM) to insert paragraph breaks based on:

- Speech pauses of 1.5 seconds or longer
- Speaker-change markers (`>>`) in manual captions
- Sentence boundaries once a paragraph reaches ~80 words (or ~45 seconds)
- A ~120-word cap for unpunctuated auto-generated captions

## Notes

- Captions must exist and be enabled on the video; English is preferred by default, with fallback to the first available caption track.
- YouTube occasionally rate-limits automated transcript requests if many videos are fetched rapidly.
