# Immediate paused preview validation

Scope: a local eight-second rights-cleared interview excerpt, in a newly imported auxiliary project. This checks player behavior and edit persistence. It does not establish human listening, recognition quality, benchmark completion, or full-source A/V sync.

## Preserved regression

The initial native run created project `96b545bb686d4c3d` through the normal file input and actual local transcription (`5b517b0bb61440e48db34fa7d9fef763`, 22 recognized words). The source is `tests/browser-smoke/fixture-8s.mp4`, SHA-256 `e97d3820ccf0aa6609499534fa20d036c76a1bade20e621ca26d9471dc5212d8`.

Cutting its first two words immediately sought the paused preview to source 0.68 s; clicking a struck word switched to Source at 0.00 s, and returning to Current edit sought 0.68 s. Reopening the saved cut exposed a real browser regression: the preview remained black at `currentTime=0.68`, `readyState=1`, `seeking=true`, `networkState=1`, and `paused=true`. This persisted for several minutes. There was no media error, page exception, or visible error notice. All recorded browser CLI exit codes and JSON `success` values were checked.

The browser received HTTP 206 for both media ranges, including the correct `Content-Range`. An independent range response returned all 937,483 source bytes with exactly the frozen SHA-256. Source/Current edit toggles did not resolve the stalled decoder. The actual Play control did, followed by Pause at 1.26664 s with `readyState=4`, `seeking=false` and a visible decoded frame.

A fresh reload captured `loadstart` already carrying 0.68 s before metadata, then three `seeking` events after `loadedmetadata`, with no `loadeddata`, `canplay`, or `seeked`. A separately labelled DOM-only diagnostic changed `preload` to `auto` on the stalled player and did not resolve it. Reloading that same media element with a single metadata-time seek completed in roughly 34 ms, both with `metadata` and `auto` preload. These diagnostic DOM experiments are not native workflow passes and changed no project or application source.

Evidence is retained in `evidence/immediate-preview/receipt.json`, `reopen-stalled.json`, `reopen-toggle-diagnostic.json`, `reopen-event-diagnostic.json`, `reopen-preload-experiment.json`, and `single-seek-experiment.json`. The black stalled-preview screenshot and decoded-frame screenshot after Play were visually inspected. The early `reopen-diagnostic.json` ran before bootstrap and is preserved for audit; it is not evidence of a loaded-player failure.

## Reproducible checks

`python3 -m unittest tests.test_immediate_preview -v` runs 14 isolated real app-handler tests in a JavaScript VM, with synthetic domain project views. The harness models metadata at readyState1 and decoded data at2, records scripted seeks, and rejects pre-decode position writes. Eight decoded-player cases passed before the fix; six delayed-load regressions failed meaningfully (`vm-regression-before-fix.json`). Native decoding and HTTP are outside that harness and require the native browser check.

`scripts/verify_immediate_preview.py` imports and actually transcribes the existing eight-second fixture through the native app. It checks paused prefix and suffix cuts, click-to-seek on struck words, Source preservation, saved reopen, the all-cut overlay, Undo and return to the exact no-cut edit state, and portable-project checksums. It uses an isolated named browser profile and closes only its own browser. Existing source projects and shared sessions are untouched.

After a failed first prefix reopen, the bounded resume path is:

```sh
python3 scripts/verify_immediate_preview.py --output evidence/immediate-preview/continued --session magic-transcript-editor-immediate-preview-fixed --resume-prefix evidence/immediate-preview/receipt.json
```

The resume validates the prior receipt, exact source hash, original raw words, original one-item undo state, and two-word cut before any native mutation. It checks the saved reopen first and reuses the completed transcription. All original failure evidence is preserved. The final strict-resume native run completed successfully at 2026-12-02 11:32:38.907739 UTC; the preserved initial regression remains part of the evidence.

## Verified result after repair

The native strict-resume run passed all 13 recorded checks on `app.js` SHA-256 `b603f1eda383016fa5f7b52f05770a06e9251746331cc6269afe55bba93218b9` and `index.html` SHA-256 `2d4feacf476f00363ad681c530c074f37d30773a3f01c93b6b5937285a3c9e2d`. The implementation now waits for the first decoded frame before seeking and preserves the latest queued seek per media asset. The full native sequence uses no Play command.

| Native scenario | Observed paused source position | Result |
| --- | ---: | --- |
| Fresh saved prefix reopen and repeated reopen | 0.68 s | Visible decoded frame; readyState4, seekingfalse |
| Prefix cut, then return from Source to Current edit | 0.68 s | Next retained frame |
| Click the struck first word | 0.00 s | Source mode |
| Cut in paused Source mode | 0.00 s | Source position preserved |
| Suffix cut and return to Current edit | 6.64 s | Last retained frame at25fps |
| Click the struck last word | 7.73 s | Source mode |
| All-word cut and saved reopen | 0.00 s | Clear “All media is cut” overlay, paused |
| Source while all words are cut | 0.00 s | Original decoded frame visible |
| Native Undo after all-cut reopen | 0.00 s | Overlay removed, exact baseline edit state restored |

Every native check reported `readyState=4`, `seeking=false`, no media error, and videoWidth854. The page error list was empty. All nine fixed-run screenshots were visually inspected, including both saved prefix reopens, suffix frame, all-cut overlay and Source reveal. DOM media state and screenshots establish decoded video behavior; no audio listening is claimed.

All 14 isolated handler tests now pass; the exact run is retained in `vm-verification-after-fix.json`. The six delayed-load cases cover no seek before decoded data, retained/struck word intent, latest intent wins, Source-to-Current edit mapping before decoding, and stale media callbacks. Remaining tests cover paused prefix/suffix edits, fractional frame rate, all-cut state, restore, and source seeking.

The owned project was restored to its exact original no-cut `edits`, raw source words, and ranges. Its immutable source SHA remains unchanged. The saved portable native project is `evidence/immediate-preview/continued/baseline-restored.mhte` (950,555 bytes), SHA-256 `f6fad8ca96a8cad32d1ab67f237a0776d0f57312bf24cfa20a856ec027d7b5ee`. Both `checksums.json` entries were read back and verified. Its raw source-word canonical SHA is `fe2940cb4c6b59e7c39fd1d333f0d266ad72f77534260b8aeaa8a76300045ace`.

Final receipts: `continued/receipt.json`, `vm-verification-after-fix.json`, `cleanup.json`, and `artifact-manifest.json`, all beneath `evidence/immediate-preview/`. Both owned browser sessions were closed. Three task-owned unused profiles were removed after fresh process and Git checks; 13,362,422 disposable bytes recovered. The shared app server and other browser sessions were preserved, then released to the parent task for its planned restart.

These passes apply to the listed source version and bounded eight-second source. Full 30-minute playback, clean offline installation and external-editor handoff have separate evidence maintained by the main build task.
