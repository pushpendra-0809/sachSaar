# Large live cases

A case of several GB is imported from a folder path and read in the background on this computer. Results appear while the
rest still runs. **Synthetic evidence only**, as everywhere in this repository.

## Run it

In the app: page **Large case**, give the folder path. Or from a terminal:

```bash
python -m modules.ingestion.large_case start  CASE_ID /path/to/folder   # --model small for less memory
python -m modules.ingestion.large_case status CASE_ID
python -m modules.ingestion.large_case pause  CASE_ID      # stops after the current part
python -m modules.ingestion.large_case resume CASE_ID      # after a pause, a crash or a restart; failed files are tried again
```

The speech model must be on the computer first (about 1.6 GB, once):
`python -c "from faster_whisper import download_model; download_model('large-v3-turbo')"`. Processing itself never goes online.

`case_notes.json` in the folder is used as for small cases. `ground_truth.json` is never opened.

## What happens to a file

1. Its SHA-256 is computed in pieces. The same bytes a second time are recorded as a duplicate and not processed again.
2. The original is kept read-only in `data/processed/large_cases/<case>/originals/`. On a Mac this is an instant copy that takes no extra space.
3. It is read in parts: 2,000 messages or rows, 10 PDF pages, one photo, about 5 minutes of sound or video. The events of a part and the
   note that it is done are saved together, so a crash can neither lose nor double anything.
4. Slow results are cached by SHA-256 and settings in `large_cases/cache.db`, and shared by all cases.

Order: chats and tables, e-mails, PDFs, photos, audio, video. The rules run after each group and after each recording.

| Kind | What is read | Position on each event | Time |
|---|---|---|---|
| Chat, SMS, call log, file metadata, e-mail | as for small cases | line or row | as for small cases |
| PDF | page text; a scan goes through text recognition | `page 3`, `page 3 line 12` | lines with a full date and time; the document's creation date. Pages are undated |
| Photo | text, EXIF | image size and the box around the text, in pixels | EXIF; else one full date and time written in the picture ("assumed"); else undated |
| Audio | speech, silence left out and listed | seconds from the start | recording start in the case notes; else the file's creation time ("assumed"); else undated |
| Video | speech, and new text on screen where the picture changes | seconds, and the box around the text | as audio |

A date in a file name is kept as a hint (`date_in_file_name`) and never used as the time. Every event in `timeline.json` has
`time_status`, `meta.time_kind` (`recorded` or `file_created`) and `meta.extraction_confidence`. The schemas in `schemas/` are unchanged:
page, box and screen positions are written in the existing `segment` text field.

The ten rules are the same. They now look only at the records inside their time window: 43,599 flags on 3,000 random cases were identical
before and after. Photos, PDF pages and text on screen are on the timeline but no rule uses them, and a missing time on them is not flagged.

## Speech

Priyanshu's `modules/transcription/transcribe.py` handles one short ingested file. `long_audio.py` beside it handles hours. It writes his JSON
format to `large_cases/<case>/transcripts/`, so `review_transcript.py` and `adapter.py` can work with it.

Two pretrained sizes were compared on the same 4.8 minutes of Hindi, Hindi with English words, and Indian English (computer voices):

| Model | Wrong words | Amounts heard right | Memory |
|---|---|---|---|
| `small` | 81% | 1 of 8 | 2.4 GB |
| `large-v3-turbo` (used) | 27% | 7 of 8 | 4.6 GB |

No model was trained or tuned. "Wrong words" counts spelling variants such as पार्शल for पार्सल as errors. One short recording is too little for
a general claim; repeat this with recorded, consented speech.

- **Processor, not GPU.** On an M2 the GPU was about 1.6 times faster, but its support in this library is experimental: it stopped with an error
  now and then, and once gave a different text for the same recording. The processor gave the same text both times. `SACHSAAR_ASR_DEVICE=mps` turns the GPU on.
- **Silence** is left out only where no speech is found at a low threshold, and every such stretch is listed under "Sound without text".
- **Speech without words.** The model sometimes stops early, and in a first full run about 8% of spoken lines had no text. Such stretches are now
  listened to again. What still gives no words is listed as "speech, but no words recognised".

## Measured

One full run on 22 December 2026: MacBook with M2 and 16 GB of memory, other programs open. SYNTHETIC case of 5.43 GB: 493 files, 500,025 chat
messages, 422 PDF pages, 481 photos, 2.5 hours of recordings (4 calls, 3 videos). It ran before `main` was merged into this branch; the rules were
then run again on it with the merged code.

| Processing | |
|---|---|
| Whole case | 65 min, of which 63 min for the recordings (about 2.4 times faster than playing them) |
| First events, all chats and tables with their flags | 2 s, 50 s |
| PDFs and photos done | under 2 min after the start |
| Most memory used by the worker | 6.4 GB while transcribing, about 0.1 GB while reading 500,000 messages |
| Disk used beside the case | 0.6 GB |

| Against the answer key | |
|---|---|
| Messages, SMS, calls, PDF pages, dated PDF lines | all found, none twice |
| Duplicates | 12 of 12 recorded |
| Planted conflicts and undated rows | 23 of 23 flagged. The 5 other flags are recordings with no start time, correctly reported as missing a time |
| Photo times | 468 of 469 right, 0 wrong, 1 left undated because the text was read too faintly |
| Text on screen in videos | 117 of 117 messages, within 1.5 s |
| Events without a source position, or with a made-up time | 0 |
| Speech: wrong words, calls / videos | 43% / 47%, spelling variants included |
| Speech: wrong characters, calls / videos | 27% / 28% |
| Speech: amounts, OTPs, cities heard right (all recordings) | 271 of 307, 59 of 78, 141 of 386 |
| Speech: start time off by | 0.3 s (median), 0.5 s (95%) |
| Spoken lines with no text at all | 4 of 1,674 |

The answer key for speech had to be corrected after the first run: voice files from an earlier, smaller case had been reused, so some cities, amounts
and codes in the key were not the ones spoken. The right text was worked out from the generator's seed and confirmed by making 12 clips again, byte for
byte the same. 61 of 1,674 lines could not be settled and may count against the engine. The generator now names voice files by what they say.

In an earlier full run the worker was killed (`kill -9`) during transcription at 532,604 events: none were lost or doubled, and it went on from the last
finished part.

## Limits

- The test case is synthetic and made by the same people as the engine. Its speech is read by the computer's own voices and is clearer than
  a real call. The results say nothing about accuracy on real calls.
- Time depends on the hours of recordings, not on the GB.
- E-mail attachments are not read. An e-mail over 64 MB is refused, with a note. Zip files are listed, not opened.
- Text recognition uses macOS. On other systems photos and videos are listed and dated, and marked "text not read".
- macOS's text recognition can stop working for the whole Mac. This happened on the test Mac after the full run, with the disk 94% full, and was not
  solved by the time of writing. The engine then finishes everything else, tries once more at the end, and marks the photos, scans and videos
  concerned as failed. Free disk space or restart the Mac, then resume. The helper that calls it was rewritten after the full run; it was checked
  on 320 photos with macOS's simpler reader, not yet with the accurate one.
- It was built and measured on a Mac. The Windows code paths are only simulated in the tests, not tried on a Windows computer.
- No speaker is identified. Rules that need to know who said something do not use recordings.
- Moving pictures without text are checked every 5 seconds until some text appears; text shown for less than that can be missed.
- If a run stops with less than 2 GB of free disk space, make room and resume.
- A large case has its own page. Accept and reject decisions and the PDF report work only for normal cases so far.

## Test it yourself

```bash
python tests/make_large_case.py data/processed/big --gb 6.7 --speech-hours 2.5 --messages 500000   # makes 5.4 GB; macOS only
python -m modules.ingestion.large_case start BIG data/processed/big/evidence
python tests/check_large_case.py BIG data/processed/big/truth.json
```
