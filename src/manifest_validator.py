import re

ALLOWED_ACTIONS = {
    "walk_and_look", "stand_idle", "react_alert",
    "talk_gesture", "point_forward", "jump_happy"
}

ALLOWED_CAMERAS = {
    "slow_push_in", "slow_pull_out", "pan_left",
    "pan_right", "static_hold", "subtle_shake"
}

DRIVE_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{10,64}$")

def validate_drive_id(file_id: str, label: str):
    if not file_id or not DRIVE_ID_PATTERN.match(str(file_id)):
        raise ValueError(f"Invalid or missing Drive File ID for {label}: {file_id}")

def validate_manifest(manifest: dict):
    required_top = ["content_id", "channel_id", "video_version", "voice", "output_channel_folder_id", "scenes"]
    for key in required_top:
        if key not in manifest:
            raise ValueError(f"Missing required manifest key: {key}")

    validate_drive_id(manifest["output_channel_folder_id"], "output_channel_folder_id")

    if not isinstance(manifest["scenes"], list) or len(manifest["scenes"]) == 0 or len(manifest["scenes"]) > 12:
        raise ValueError("Manifest must contain between 1 and 12 scenes.")

    for idx, scene in enumerate(manifest["scenes"]):
        dur = int(scene.get("duration_seconds", 5))
        if dur < 1 or dur > 20:
            raise ValueError(f"Scene {idx} duration out of bounds (1-20s): {dur}")

        validate_drive_id(scene["background"]["drive_file_id"], f"scene[{idx}].background")
        validate_drive_id(scene["character"]["drive_file_id"], f"scene[{idx}].character")

        if scene.get("overlay") and scene["overlay"].get("drive_file_id"):
            validate_drive_id(scene["overlay"]["drive_file_id"], f"scene[{idx}].overlay")

        if scene.get("sfx") and scene["sfx"].get("drive_file_id"):
            validate_drive_id(scene["sfx"]["drive_file_id"], f"scene[{idx}].sfx")

        if scene["character"].get("action") not in ALLOWED_ACTIONS:
            scene["character"]["action"] = "stand_idle"

        if scene.get("camera") not in ALLOWED_CAMERAS:
            scene["camera"] = "slow_push_in"
