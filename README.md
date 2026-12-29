# voicetail

Removes the loud noise burst at the end of AI-generated voice files.

## Why it happens

Some AI voice services add a hidden provenance block (C2PA) to a WAV file, after the sound. Players that read WAV files properly skip it. Scripts that treat everything after the header as sound turn it into a short, loud burst of noise, often when converting to MP3 or joining clips.

voicetail keeps only the sound, trims trailing silence and adds a 30 ms fade at each end. Your original file is never changed.

## Use it

You need Python 3.9 or newer. WAV files need nothing else. Other formats, such as MP3, need [ffmpeg](https://ffmpeg.org).

```bash
python3 voicetail.py check voice.wav               # report problems, change nothing
python3 voicetail.py clean voice.wav               # writes voice.clean.wav
python3 voicetail.py clean voice.wav -o voice.mp3  # clean and convert
```

After cleaning, it reads the new file back and measures the last quarter of a second. The exit code is 0 when every file is fine and 1 when any file needs attention, so you can use it in scripts.

| Option | What it does |
| :--- | :--- |
| `-o FILE` | Choose the output file (one input only) |
| `--fade MS` | Fade length, 30 by default |
| `--no-trim` | Keep trailing silence |
| `--save-manifest` | Save the provenance block next to the output |
| `--force` | Replace an existing output file |

## Limits

- **Noise already in an MP3** can be detected but not removed. Clean the original WAV instead.
- `check` can occasionally flag normal speech that ends on a very sharp sound.
- WAV files over 4 GB (RF64) are not supported.

## Be honest about AI voices

The hidden block marks a file as AI-generated, and the cleaned copy no longer carries it. This tool is for fixing noise, not for passing off AI voices as real people. Tell your listeners when a voice is AI-generated; the law in some places requires it.

## Tests

```bash
python3 -m unittest
```

## License

MIT
