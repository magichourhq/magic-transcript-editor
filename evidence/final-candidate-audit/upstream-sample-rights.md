# Nested upstream sample audio

The exact whisper.cpp corresponding-source archive
`4d46e659151f31535b3947e322a58b0c604d3cbe93dfb284294e989a19d25ad7`
contains these upstream test clips. The two WAV files are byte-identical.

| Path below `whisper.cpp-96ec4d9823e9d0211944172da35f9f29134af990/` | Bytes | SHA-256 |
| --- | ---: | --- |
| `samples/jfk.wav` | 352,078 | `59dfb9a4acb36fe2a2affc14bacbee2920ff435cb13cc314a08c13f66ba7860e` |
| `bindings/go/samples/jfk.wav` | 352,078 | `59dfb9a4acb36fe2a2affc14bacbee2920ff435cb13cc314a08c13f66ba7860e` |
| `samples/jfk.mp3` | 76,447 | `20d3323a2bcce6f25498b8911a397503a0a99fa92b6ba58d62788cb42b6e5459` |

These are upstream recognizer examples carried inside its source distribution.
They are not Magic Transcript Editor assets, the licensed interview, or locally
generated eSpeak output. The retained upstream LICENSE is MIT; the samples
README describes test audio without a sample-specific rights grant or exception.
Repository inclusion alone is not the basis of the following identification.

The [JFK Library's specific inaugural sound-recording record](https://www.jfklibrary.org/asset-viewer/archives/jfkwha-001)
identifies JFKWHA-001, records its archival creator as the US Army's White House
signal agency, and explicitly marks its copyright status **Public Domain**.
This is the audio record itself, rather than only a transcript. The associated
[official film record](https://www.jfklibrary.org/learn/about-jfk/historic-speeches/inaugural-address)
independently carries that status. These primary records were read on 2026-12-02.

One publicly accessible audio download linked directly by the sound-recording
page was fetched, bounded to 40 MiB. Its actual size was 36,977,985 bytes and its
SHA-256 was
`4d6b9c0e9bf3c82ab48e83dfcc64d4f173454d5efc870430941ded2b6f33727c`.
The nested samples and official audio were independently decoded by FFmpeg to
mono 2,000 Hz floating-point samples. No recognizer or human listening was used.

The complete 11-second WAV clip's raw waveform correlation was only 0.2368 at
822.8825 seconds in the official recording. That result is retained and does
not establish a bit-identical audio master. One-second window correlations were
0.2503–0.7498 in absolute value, with consistent positions near the same passage.
A separately declared 10 ms RMS-energy fingerprint of the entire clip produced
correlation **0.968830465 at 822.88 seconds**, compared with 0.480479718 for the
best alternative outside a one-second neighborhood. No time stretch or fitted
filter was used. The MP3 and WAV common-start waveform correlation was
**0.999976933** over their shared 11 seconds; the MP3 decoder produced an extra
19 ms at its end.

Together, the official rights metadata and measured fingerprint support an
evidence-based identification of these clips as the same public-domain
government performance in a different audio encoding/master. This is an
inference from the measured signals. The exact historical conversion chain is
not documented, and no bit-identical derivation, human hearing result, blanket
license for every upstream asset, or rights warranty is claimed. The MIT and
GCC runtime notices remain independently applicable to their software components.

If a later distribution requires a source archive with no audio at any depth,
a derived archive can omit precisely these three optional test clips while
retaining all source used to build the CLI. That would require a new source
archive hash, explicit modification/deletion provenance, amended pack/verifier
metadata and a newly tested package. The current pinned archive was preserved;
no filtered archive was produced or substituted here.

The exact commands, download headers/hashes, decoded-signal hashes and measured
results remain in `upstream-audio-comparison.json`, `upstream-audio-windows.json`,
`upstream-audio-envelope.json` and `upstream-sample-variants.json`. Their scripts
are adjacent. The official MP3 scratch was then retired after verified process
shutdown and unchanged bundle/source checks, with its reconstruction URL and
hash retained in `public-audio-scratch-retirement.json`.
