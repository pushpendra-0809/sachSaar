
import json
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]

TRANSCRIPT_FILE = (
    BASE_DIR / "data" / "synthetic_cases" /
    "transcript_sample_2_new.json"
)


def load_transcript():
    with open(TRANSCRIPT_FILE, "r", encoding="utf-8") as file:
        return json.load(file)


def save_transcript(data):
    with open(TRANSCRIPT_FILE, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=4)


def review_segments():
    data = load_transcript()

    print("\n===== SACHSAAR TRANSCRIPT REVIEW =====")
    print("Hindi: Devanagari | English: Roman script")
    print("\nCommands:")
    print("  Enter = Skip segment")
    print("  q     = Quit review")
    print("  Type correction = Save reviewed text\n")

    pending_segments = [
        segment for segment in data["segments"]
        if segment["review_status"] != "reviewed"
    ]

    if not pending_segments:
        print("All segments have been reviewed!")
        return

    print(f"Pending segments: {len(pending_segments)}")

    for segment in pending_segments:
        print("\n" + "-" * 55)
        print(f"Segment: {segment['segment_id']}")
        print(f"Timestamp: {segment['start']} - {segment['end']} sec")
        print(f"Original: {segment['raw_text']}")

        correction = input("\nEnter Hinglish correction: ").strip()

        if correction.lower() == "q":
            print("\nReview stopped. All previous corrections are saved.")
            break

        if correction == "":
            print("Skipped. Segment remains pending.")
            continue

        segment["display_text"] = correction
        segment["review_status"] = "reviewed"

        save_transcript(data)
        print("Correction saved!")

    reviewed_count = sum(
        1 for segment in data["segments"]
        if segment["review_status"] == "reviewed"
    )

    print("\n===== REVIEW SUMMARY =====")
    print(f"Total segments: {len(data['segments'])}")
    print(f"Reviewed: {reviewed_count}")
    print(f"Pending: {len(data['segments']) - reviewed_count}")


if __name__ == "__main__":
    review_segments()
