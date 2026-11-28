import os
import io
import json
import asyncio
import subprocess
import edge_tts
from PIL import Image
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaFileUpload
from manifest_validator import validate_manifest, validate_drive_id

WORK_DIR = "/tmp/render_work"
os.makedirs(WORK_DIR, exist_ok=True)

def get_drive_service():
    creds_json = os.environ.get("GDRIVE_SERVICE_ACCOUNT_JSON")
    if not creds_json:
        raise RuntimeError("Missing GDRIVE_SERVICE_ACCOUNT_JSON secret.")
    info = json.loads(creds_json)
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/drive"]
    )
    return build("drive", "v3", credentials=creds)

def download_file(service, file_id: str, dest_path: str):
    if os.path.exists(dest_path):
        return dest_path
    request = service.files().get_media(fileId=file_id)
    with io.FileIO(dest_path, "wb") as fh:
        downloader = MediaIoBaseDownload(fh, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
    return dest_path

def normalize_image(img_path: str, out_path: str, is_bg: bool):
    img = Image.open(img_path).convert("RGBA")
    if is_bg:
        # Scale slightly larger (800x1422) so zoompan has headroom without pixelation
        img = img.resize((800, 1422), Image.Resampling.LANCZOS)
    else:
        img = img.resize((720, 1280), Image.Resampling.LANCZOS)
    img.save(out_path, "PNG")
    return out_path

async def generate_tts(text: str, voice_id: str, pitch, rate, out_mp3: str):
    pitch_str = str(pitch).strip() if pitch is not None else "+0Hz"
    if not pitch_str.startswith(("+", "-")):
        pitch_str = f"+{pitch_str}"
    if not pitch_str.endswith("Hz"):
        pitch_str = f"{pitch_str}Hz"

    rate_str = str(rate).strip() if rate is not None else "+0%"
    if not rate_str.startswith(("+", "-")):
        rate_str = f"+{rate_str}"
    if not rate_str.endswith("%"):
        rate_str = f"{rate_str}%"

    try:
        communicate = edge_tts.Communicate(text=text, voice=str(voice_id), pitch=pitch_str, rate=rate_str)
        await communicate.save(out_mp3)
    except Exception as e:
        print(f"WARNING: edge-tts failed ({e}), falling back to offline espeak-ng...")
        wav_path = out_mp3.replace(".mp3", ".wav")
        subprocess.run(["espeak-ng", "-s", "155", "-w", wav_path, text], check=True)
        subprocess.run(["ffmpeg", "-y", "-i", wav_path, "-c:a", "libmp3lame", "-q:a", "4", out_mp3], check=True)

def format_ass_time(seconds: float) -> str:
    hrs = int(seconds // 3600)
    mins = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    cs = int(round((seconds - int(seconds)) * 100))
    return f"{hrs}:{mins:02d}:{secs:02d}.{cs:02d}"

def build_ass_subtitles(scenes: list, ass_path: str):
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 720
PlayResY: 1280

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,44,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,3,1,2,40,40,220,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    cursor = 0.0
    lines = [header]
    for sc in scenes:
        dur = float(sc["duration_seconds"])
        caption = sc.get("caption_text", "").replace("\n", " ").strip()
        if caption:
            start_str = format_ass_time(cursor + 0.1)
            end_str = format_ass_time(cursor + dur - 0.1)
            lines.append(f"Dialogue: 0,{start_str},{end_str},Default,,0,0,0,,{caption}")
        cursor += dur
    with open(ass_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

def render_scene(idx: int, sc: dict, drive_service) -> str:
    dur = int(sc["duration_seconds"])
    fps = 24
    frames = dur * fps

    raw_bg = download_file(drive_service, sc["background"]["drive_file_id"], f"{WORK_DIR}/raw_bg_{idx}.png")
    raw_char = download_file(drive_service, sc["character"]["drive_file_id"], f"{WORK_DIR}/raw_char_{idx}.png")

    bg_png = normalize_image(raw_bg, f"{WORK_DIR}/bg_{idx}.png", is_bg=True)
    char_png = normalize_image(raw_char, f"{WORK_DIR}/char_{idx}.png", is_bg=False)

    has_overlay = bool(sc.get("overlay") and sc["overlay"].get("drive_file_id"))
    if has_overlay:
        raw_ov = download_file(drive_service, sc["overlay"]["drive_file_id"], f"{WORK_DIR}/raw_ov_{idx}.png")
        ov_png = normalize_image(raw_ov, f"{WORK_DIR}/ov_{idx}.png", is_bg=False)

    # Camera zoom/pan expression
    cam = sc.get("camera", "slow_push_in")
    if cam == "slow_push_in":
        zp = f"zoompan=z='min(zoom+0.0015,1.15)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=720x1280:fps={fps}"
    elif cam == "pan_left":
        zp = f"zoompan=z=1.1:x='(iw-iw/zoom)*(1-on/{frames})':y='ih/2-(ih/zoom/2)':d={frames}:s=720x1280:fps={fps}"
    else:
        zp = f"zoompan=z=1.05:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=720x1280:fps={fps}"

    # Character action expression
    act = sc["character"].get("action", "stand_idle")
    if act == "walk_and_look":
        char_xy = "x='min(0,-80+t*20)':y='20+6*sin(t*6)'"
    elif act == "react_alert":
        char_xy = "x='0':y='max(0,30-t*25)'"
    else:
        char_xy = "x='0':y='15+4*sin(t*3)'"

    scene_mp4 = f"{WORK_DIR}/scene_{idx}.mp4"
    inputs = ["-loop", "1", "-t", str(dur), "-i", bg_png, "-loop", "1", "-t", str(dur), "-i", char_png]

    if has_overlay:
        inputs += ["-loop", "1", "-t", str(dur), "-i", ov_png]
        filter_complex = (
            f"[0:v]{zp}[bg];"
            f"[bg][1:v]overlay={char_xy}:shortest=1[tmp];"
            f"[tmp][2:v]overlay=0:0:shortest=1,format=yuv420p[v]"
        )
    else:
        filter_complex = (
            f"[0:v]{zp}[bg];"
            f"[bg][1:v]overlay={char_xy}:shortest=1,format=yuv420p[v]"
        )

    cmd = [
        "ffmpeg", "-y", *inputs,
        "-filter_complex", filter_complex,
        "-map", "[v]", "-r", str(fps), "-c:v", "libx264", "-pix_fmt", "yuv420p", scene_mp4
    ]
    subprocess.run(cmd, check=True)
    return scene_mp4

def main():
    manifest_file_id = os.environ.get("MANIFEST_FILE_ID", "").strip()
    validate_drive_id(manifest_file_id, "MANIFEST_FILE_ID")

    drive = get_drive_service()
    manifest_path = download_file(drive, manifest_file_id, f"{WORK_DIR}/manifest.json")
    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    validate_manifest(manifest)

    # 1. Render individual 2.5D video scenes
    scene_files = []
    full_narration_parts = []
    for idx, sc in enumerate(manifest["scenes"]):
        mp4 = render_scene(idx, sc, drive)
        scene_files.append(mp4)
        full_narration_parts.append(sc.get("narration", ""))

    # 2. Concatenate video scenes
    concat_txt = f"{WORK_DIR}/concat.txt"
    with open(concat_txt, "w", encoding="utf-8") as f:
        for sf in scene_files:
            f.write(f"file '{sf}'\n")

    concat_mp4 = f"{WORK_DIR}/concat_video.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_txt, "-c", "copy", concat_mp4
    ], check=True)

    # 3. Generate neural TTS voiceover
    narration_text = " ".join(full_narration_parts).strip()
    voice_mp3 = f"{WORK_DIR}/voiceover.mp3"
    voice_cfg = manifest["voice"]
    asyncio.run(generate_tts(
        narration_text,
        voice_cfg.get("voice_id", "en-US-ChristopherNeural"),
        voice_cfg.get("pitch", "+0Hz"),
        voice_cfg.get("rate", "+0%"),
        voice_mp3
    ))

    # 4. Build styled .ass subtitles
    ass_path = f"{WORK_DIR}/captions.ass"
    build_ass_subtitles(manifest["scenes"], ass_path)

    # 5. Burn captions & mix audio into final vertical MP4
    out_filename = f"{manifest['content_id']}_v{manifest['video_version']}.mp4"
    final_mp4 = f"{WORK_DIR}/{out_filename}"
    subprocess.run([
        "ffmpeg", "-y",
        "-i", concat_mp4,
        "-i", voice_mp3,
        "-vf", f"ass={ass_path}",
        "-c:v", "libx264", "-preset", "fast", "-crf", "23",
        "-c:a", "aac", "-b:a", "128k",
        "-shortest", final_mp4
    ], check=True)

    # 6. Upload final MP4 to the channel's RENDERS_FINAL subfolder (or channel folder)
    target_folder_id = str(manifest["output_channel_folder_id"]).strip()
    query = f"'{target_folder_id}' in parents and name='RENDERS_FINAL' and mimeType='application/vnd.google-apps.folder' and trashed=false"
    res = drive.files().list(q=query, fields="files(id)").execute().get("files", [])
    upload_parent_id = res[0]["id"] if res else target_folder_id

    file_metadata = {"name": out_filename, "parents": [upload_parent_id]}
    media = MediaFileUpload(final_mp4, mimetype="video/mp4", resumable=True)
    uploaded = drive.files().create(body=file_metadata, media_body=media, fields="id, webViewLink").execute()

    print(f"RENDER_SUCCESS_FILE_ID={uploaded['id']}")
    print(f"RENDER_SUCCESS_URL={uploaded.get('webViewLink', '')}")

if __name__ == "__main__":
    main()
