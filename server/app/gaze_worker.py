"""Screen-relative head direction from a single actor's still. Runs on CPU in ComfyUI's Python.

The bundled March 2023 YuNet weights are from opencv/opencv_zoo, models/face_detection_yunet.
See models/YuNet-LICENSE.txt for the model license.
"""
import sys
import base64
import json
import wave
from pathlib import Path

import cv2
import numpy as np


def nose_offset(detector, image):
    _, faces = detector.detect(image)
    if faces is None:
        return None
    face = max(faces, key=lambda row: row[2] * row[3])
    eyes = face[4:8].reshape(2, 2)
    axis = eyes[1] - eyes[0]
    if axis[0] < 0:
        axis = -axis
    span = float(axis @ axis)
    return float((face[8:10] - eyes.mean(axis=0)) @ axis) / span if span > 36 else None


def head_side(image):
    height, width = image.shape[:2]
    width, height = 640, max(32, round(640 * height / width))
    image = cv2.resize(image, (width, height), interpolation=cv2.INTER_AREA)
    model = Path(__file__).with_name("models") / "face_detection_yunet_2023mar.onnx"
    detector = cv2.FaceDetectorYN.create(str(model), "", (width, height), 0.85)
    offset = nose_offset(detector, image)
    reflected = nose_offset(detector, cv2.flip(image, 1))
    if offset is None or reflected is None or offset * reflected >= 0 or abs(offset - reflected) < 0.19:
        return None  # a frontal face can still look to one side with the eyes
    return "right" if offset > reflected else "left"


def face_center(path):
    image = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    if image is None:
        return None
    if image.ndim == 3 and image.shape[2] == 4:
        alpha = image[:, :, 3:] / 255.
        image = (image[:, :, :3] * alpha + 128 * (1 - alpha)).astype(np.uint8)
    h, w = image.shape[:2]
    size = (640, max(32, round(640 * h / w)))
    model = Path(__file__).with_name("models") / "face_detection_yunet_2023mar.onnx"
    detector = cv2.FaceDetectorYN.create(str(model), "", size, .68)
    _, faces = detector.detect(cv2.resize(image, size, interpolation=cv2.INTER_AREA))
    if faces is None:
        return None
    x, y, width, height = max(faces, key=lambda row: row[2] * row[3])[:4]
    return [float((x + width/2) / size[0]), float((y + height/2) / size[1])]


def single_motion(video, start, duration):
    cap = cv2.VideoCapture(video)
    directions, rolls, positions = [], [], []
    model = Path(__file__).with_name("models") / "face_detection_yunet_2023mar.onnx"
    detector = cv2.FaceDetectorYN.create(str(model), "", (768, 432), .72)
    try:
        for fraction in (.15, .5, .85, .97):
            cap.set(cv2.CAP_PROP_POS_MSEC, (start + duration * fraction) * 1000)
            ok, frame = cap.read()
            if not ok:
                continue
            directions.append(head_side(frame))
            image = cv2.resize(frame, (768, 432))
            _, faces = detector.detect(image)
            if faces is None:
                rolls.append(None)
                positions.append(None)
                continue
            face = max(faces, key=lambda row: row[2] * row[3])
            positions.append({"center": float(face[0] + face[2] / 2) / 768,
                              "mouth_edge": bool(min(face[10], face[12]) < 768 * .02
                                                 or max(face[10], face[12]) > 768 * .98)})
            eyes = sorted(face[4:8].reshape(2, 2), key=lambda p: p[0])
            axis = eyes[1] - eyes[0]
            rolls.append(float(np.degrees(np.arctan2(axis[1], axis[0]))))
    finally:
        cap.release()
    last = directions[-2:]
    out = {"end_head": last[0] if len(last) == 2 and last[0] == last[1] else None}
    if len(rolls) == 4 and rolls[0] is not None and all(r is not None for r in rolls[-2:]):
        out["tilt_change"] = min(abs(r - rolls[0]) for r in rolls[-2:])
    # An actor can leave the picture while still looking in the right direction.
    # Require both displacement and a mouth at the edge, so a tight portrait or
    # a permitted pan alone does not cause a redraw (1130 chapter 1).
    if len(positions) == 4 and positions[1]:
        end = positions[-1]
        if end:
            out["face_exits"] = (end["mouth_edge"] and abs(end["center"] - positions[1]["center"]) > .15)
        elif positions[-2]:
            end = positions[-2]
            out["face_exits"] = ((end["center"] < .2 or end["center"] > .8)
                                 and abs(end["center"] - positions[1]["center"]) > .15)
    return out


def eye_crops(video, start, duration):
    """Keep native eye detail: a full 640px frame reduced the face to about 80px."""
    cap = cv2.VideoCapture(video)
    model = Path(__file__).with_name("models") / "face_detection_yunet_2023mar.onnx"
    pictures = []
    try:
        for fraction in (.12, .5, .97):
            cap.set(cv2.CAP_PROP_POS_MSEC, (start + max(0, duration - .05) * fraction) * 1000)
            ok, frame = cap.read()
            if not ok:
                return []
            h, w = frame.shape[:2]
            detector = cv2.FaceDetectorYN.create(str(model), "", (w, h), .7)
            _, faces = detector.detect(frame)
            if faces is None or len(faces) != 1:
                return []
            x, y, fw, fh = faces[0][:4]
            if min(fw, fh) < 60:
                return []
            crop = frame[max(0, round(y - .25*fh)):min(h, round(y + 1.25*fh)),
                         max(0, round(x - .25*fw)):min(w, round(x + 1.25*fw))]
            if not crop.size:
                return []
            if max(crop.shape[:2]) > 640:
                scale = 640 / max(crop.shape[:2])
                crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            ok, encoded = cv2.imencode('.jpg', crop, [cv2.IMWRITE_JPEG_QUALITY, 94])
            if not ok:
                return []
            pictures.append(base64.b64encode(encoded).decode('ascii'))
    finally:
        cap.release()
    return pictures


def _speech_windows(levels, tiles, fps):
    """Keep a stable mouth sample from each sustained burst of the recorded line."""
    width = max(5, round(.20 * fps))
    peak = max(levels, default=0.)
    floor = max(.008, peak * .14)
    bursts = []
    previous = -2
    for i in range(len(tiles) - width + 1):
        sound = levels[i:i + width]
        window = tiles[i:i + width]
        if min(sound) < floor or max(sound) < .35 * peak or any(tile is None for tile in window):
            continue
        # Allow a little tracking jitter as the head or camera moves. A held open
        # vowel also scores highly; only the later visual check can reject a window.
        center = window[width // 2][16:36, 27:69]
        if center.std() < 5:
            continue
        similarity = min(cv2.matchTemplate(tile[5:46, 12:84], center, cv2.TM_CCOEFF_NORMED).max()
                         for tile in window)
        if similarity < .70:
            continue
        if i > previous + 1:
            bursts.append((similarity, i))
        elif similarity > bursts[-1][0]:
            bursts[-1] = (similarity, i)
        previous = i
    # Bound the vision cost for longer lines; keep both ends of the dialogue.
    if len(bursts) > 3:
        bursts = [bursts[0], max(bursts[1:-1]), bursts[-1]]
    return [np.linspace(i, i + width - 1, 5).round().astype(int) for _, i in bursts]


def _speech_crops(portraits, indices):
    pictures = []
    for index in indices:
        crop = portraits[index]
        if crop is None or not crop.size:
            return []
        ok, jpg = cv2.imencode('.jpg', crop, [cv2.IMWRITE_JPEG_QUALITY, 94])
        if not ok:
            return []
        pictures.append(base64.b64encode(jpg).decode('ascii'))
    return pictures


def _landmark_input(frame, face):
    x, y, w, h = face[:4]
    left, right = sorted(face[4:8].reshape(2, 2), key=lambda p: p[0])
    axis = right - left
    center = (float(x + .5*w), float(y + .49*h))
    scale = 192 / (1.48 * max(w, h))
    matrix = cv2.getRotationMatrix2D(center, float(np.degrees(np.arctan2(axis[1], axis[0]))), scale)
    matrix[:, 2] += np.array([96, 96]) - center
    roi = cv2.warpAffine(frame, matrix, (192, 192), borderMode=cv2.BORDER_REPLICATE)
    corners = cv2.transform(face[10:14].reshape(1, 2, 2), matrix)[0]
    return roi, corners.mean(axis=0)


def _voiced_lip_gap(inputs, voiced, fps, windows=()):
    indices = np.flatnonzero(voiced)
    if len(indices) < max(10, round(.45 * fps)) or not hasattr(cv2.dnn, 'readNetFromTFLite'):
        return {}
    sampled = indices[np.linspace(0, len(indices) - 1, min(32, len(indices)), dtype=int)]
    wanted = sorted(set(sampled).union(*(set(w) for w in windows)))
    # MediaPipe 0.10.14 Face Mesh, Apache 2.0 (models/MediaPipe-LICENSE.txt).
    # Read the inner-lip distance perpendicular to the mouth, relative to its width.
    model = Path(__file__).with_name('models') / 'face_landmark.tflite'
    try:
        net = cv2.dnn.readNetFromTFLite(str(model))
        gaps = {}
        for i in wanted:
            if inputs[i] is None:
                continue
            roi, expected = inputs[i]
            net.setInput(cv2.dnn.blobFromImage(roi, 1/255., swapRB=True))
            points = net.forward().reshape(-1, 3)[:, :2]
            corners = points[[61, 291]]
            axis = corners[1] - corners[0]
            width = float(np.linalg.norm(axis))
            if width >= 6 and np.linalg.norm(corners.mean(axis=0) - expected) < .60 * width:
                normal = np.array([-axis[1], axis[0]]) / width
                gaps[i] = abs(float((points[14] - points[13]) @ normal)) / width
    except cv2.error:
        return {}  # Older OpenCV builds still use the existing visual speech checks.
    values = [gaps[i] for i in sampled if i in gaps]
    if len(values) < .9 * len(sampled):
        return {}
    # A widespread, nearly sealed mouth through both halves of voiced speech is stronger
    # evidence than one open frame on a contact sheet. Missing faces never count as closed.
    halves = np.array_split(sampled, 2)
    sealed = (len(indices) >= .5 * fps and np.mean(np.asarray(values) < .06) >= .85 and
              all(sum(i in gaps and gaps[i] < .06 for i in half) / len(half) >= .75 for half in halves))
    # Skip a redundant visual check only for the exact five frames with two sizeable
    # changes of aperture. A held-open vowel, single excursion or an untracked face falls back.
    moving = []
    for w in windows:
        if all(i in gaps for i in w):
            a = [gaps[i] for i in w]
            if max(a) >= .14 and any((a[j] - min(a[:j]) >= .06 and a[j] - min(a[j+1:]) >= .06) or
                                     (max(a[:j]) - a[j] >= .06 and max(a[j+1:]) - a[j] >= .06)
                                     for j in range(1, len(a)-1)):
                moving.append(int(w[0]))
    return {'lip_gap_median': float(np.median(values)), 'lip_gap_p90': float(np.quantile(values, .9)),
            'sealed_in_both_halves': bool(sealed), 'moving_windows': moving}


def single_speech(video, voice, start, duration, advance):
    """Flag near-static mouths during audible speech, for a visual confirmation.

    Head movement after the line must not disguise a closed mouth during the line.
    This is a conservative screening measure, not a phoneme-level sync score.
    """
    with wave.open(voice, 'rb') as wav:
        if wav.getsampwidth() != 2:
            return {}
        rate, channels = wav.getframerate(), wav.getnchannels()
        wav.setpos(min(wav.getnframes(), round((start + advance) * rate)))
        samples = np.frombuffer(wav.readframes(round(duration * rate)), dtype='<i2').astype(float)
        samples = samples.reshape(-1, channels).mean(axis=1) / 32768
    cap = cv2.VideoCapture(video)
    fps = cap.get(cv2.CAP_PROP_FPS)
    if fps < 1 or not len(samples):
        cap.release()
        return {}
    cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000)
    model = Path(__file__).with_name('models') / 'face_detection_yunet_2023mar.onnx'
    detector = None
    levels, motion, darkness, portraits, tiles = [], [], [], [], []
    landmark_inputs = []
    previous = None
    try:
        for i in range(round(duration * fps)):
            ok, frame = cap.read()
            if not ok:
                break
            audio = samples[round(i * rate / fps):round((i + 1) * rate / fps)]
            levels.append(float(np.sqrt(np.mean(audio ** 2))) if len(audio) else 0.)
            motion.append(np.nan); darkness.append(np.nan); portraits.append(None)
            tiles.append(None)
            landmark_inputs.append(None)
            h, w = frame.shape[:2]
            if detector is None:
                detector = cv2.FaceDetectorYN.create(str(model), '', (w, h), .65)
            _, faces = detector.detect(frame)
            if faces is None:
                previous = None
                continue
            face = max(faces, key=lambda f: f[2] * f[3])
            ends = sorted(face[10:14].reshape(2, 2), key=lambda p: p[0])
            axis = ends[1] - ends[0]
            radius = float(np.linalg.norm(axis)) * .85
            if radius < 9:
                previous = None
                continue
            center = (ends[0] + ends[1]) / 2
            matrix = cv2.getRotationMatrix2D(tuple(map(float, center)), float(np.degrees(np.arctan2(axis[1], axis[0]))), 48 / radius)
            matrix[:, 2] += np.array([48, 24]) - center
            tile = cv2.warpAffine(frame, matrix, (96, 48), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
            gray_tile = cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY)
            if len(faces) == 1:
                tiles[-1] = gray_tile
                if levels[-1] > .015:
                    landmark_inputs[-1] = _landmark_input(frame, face)
            gray = gray_tile.astype(float)
            darkness[-1] = -float(np.percentile(gray[12:36, 15:81], 15))
            if previous is not None:
                motion[-1] = float(np.abs(gray - previous).mean())
            previous = gray
            x, y, fw, fh = face[:4]
            portraits[-1] = frame[max(0, round(y + .35 * fh)):min(h, round(y + 1.1 * fh)),
                                  max(0, round(x - .1 * fw)):min(w, round(x + 1.1 * fw))].copy()
    finally:
        cap.release()
    if not levels:
        return {}
    result = {}
    windows = []
    selected = _speech_windows(levels, tiles, fps)
    voiced = np.array(levels) > max(.015, max(levels) * .18)
    result.update(_voiced_lip_gap(landmark_inputs, voiced, fps, selected))
    moving = result.pop('moving_windows', [])
    for indices in selected:
        if int(indices[0]) in moving:
            continue
        pictures = _speech_crops(portraits, indices)
        if pictures:
            windows.append({'start_sec': round(int(indices[0]) / fps, 3), 'images': pictures})
    result['speech_windows'] = windows
    valid = voiced & np.isfinite(motion) & np.isfinite(darkness)
    # Keep mouth crops distributed over the audible sentence. A single apparent
    # opening in a short window can otherwise approve an almost closed mouth.
    available = np.array([p is not None for p in portraits]) & voiced
    if (windows or result.get('lip_gap_p90', 1) < .045) and available.sum() >= 7:
        indices = np.flatnonzero(available)
        result['utterance_images'] = _speech_crops(portraits, indices[np.linspace(0, len(indices) - 1, 7, dtype=int)])
    if valid.sum() < 10 or valid.sum() < voiced.sum() * .8:
        return result
    movement = float(np.asarray(motion)[valid].mean())
    variation = float(np.asarray(darkness)[valid].std())
    result.update(mouth_motion=round(movement, 3), mouth_variation=round(variation, 3))
    # A late head dip can inflate both measures while the lips stay almost still
    # through most of the sentence. Broaden screening, then confirm articulation
    # visually; these thresholds alone must never reject a clip.
    if movement < 10.0 and variation < 15.0:
        indices = np.flatnonzero(valid)
        result['speech_images'] = _speech_crops(portraits, indices[np.linspace(0, len(indices) - 1, 5, dtype=int)])
    return result


def speaking_side(video, voice, start, duration, advance, metrics=None):
    """Only call a clear winner when both faces are readable during the actual voiced frames."""
    with wave.open(voice, "rb") as wav:
        if wav.getsampwidth() != 2:
            return "unclear"
        rate = wav.getframerate()
        wav.setpos(min(wav.getnframes(), round((start + advance) * rate)))
        samples = np.frombuffer(wav.readframes(round(duration * rate)), dtype="<i2").astype(float)
        samples = samples.reshape(-1, wav.getnchannels()).mean(axis=1)
    cap = cv2.VideoCapture(video)
    try:
        fps = cap.get(cv2.CAP_PROP_FPS)
        if fps < 1 or not len(samples):
            return "unclear"
        cap.set(cv2.CAP_PROP_POS_FRAMES, round(start * fps))
        model = Path(__file__).with_name("models") / "face_detection_yunet_2023mar.onnx"
        detector = cv2.FaceDetectorYN.create(str(model), "", (768, 432), .72)
        levels, movement, scales = [], [], []
        previous = None
        for i in range(round(duration * fps)):
            ok, frame = cap.read()
            if not ok:
                break
            sound = samples[round(i * rate / fps):round((i + 1) * rate / fps)]
            levels.append(np.sqrt(np.mean(sound ** 2)) if len(sound) else 0.)
            movement.append([np.nan, np.nan])
            scales.append([np.nan, np.nan])
            image = cv2.resize(frame, (768, 432))
            _, faces = detector.detect(image)
            if faces is None or len(faces) < 2:
                previous = None
                continue
            pair = sorted(sorted(faces, key=lambda f: -f[2] * f[3])[:2], key=lambda f: f[0] + f[2] / 2)
            scales[-1] = [f[3] for f in pair]
            tiles = []
            for face in pair:
                corners = face[10:14].reshape(2, 2)
                x, y = np.round(corners.mean(axis=0)).astype(int)
                radius = round(abs(corners[1, 0] - corners[0, 0]) * .72)
                if radius < 5:
                    break
                height = max(3, round(radius * .6))
                crop = image[max(0, y-height):y+height, max(0, x-radius):x+radius]
                if not crop.size:
                    break
                tiles.append(cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (32, 16)).astype(float))
            if len(tiles) != 2:
                previous = None
                continue
            if previous is not None:
                movement[-1] = [np.abs(a-b).mean() for a, b in zip(tiles, previous)]
            previous = tiles
    finally:
        cap.release()
    if not levels:
        return "unclear"
    if metrics is not None and len(scales) >= 12:
        windows = np.array_split(np.asarray(scales), 4)
        sizes = [w[np.isfinite(w).all(axis=1)] for w in windows]
        if all(len(w) >= 3 for w in sizes):
            start_size = np.median(sizes[0], axis=0)
            metrics["push_in"] = round(float(max((np.median(w, axis=0) / start_size).min() for w in sizes)), 2)
    loud = np.array(levels) > max(80., max(levels) * .12)
    motion = np.asarray(movement)
    valid = loud & np.isfinite(motion).all(axis=1)
    if valid.sum() < max(7, .5 * loud.sum()):
        return "unclear"
    left, right = motion[valid].mean(axis=0)
    ratio = 2.7 if valid.sum() >= .75 * loud.sum() else 5.0
    if max(left, right) < 5 or max(left, right) < ratio * max(1., min(left, right)):
        return "unclear"
    return "left" if left > right else "right"


def extra_people(video):
    """Frames (every 4th) where a one-person clip shows two or more faces at least 20 px tall at 768x432, and how
    many faces the first frame has (a second face already in the start picture is not a passer-by). 1846 chapter 7
    (2026-11-19): two people walked across in front of the speaker."""
    cap = cv2.VideoCapture(video)
    model = Path(__file__).with_name("models") / "face_detection_yunet_2023mar.onnx"
    detector = cv2.FaceDetectorYN.create(str(model), "", (768, 432), .72)
    first, frames, i = None, [], 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if i % 4 == 0:
                _, faces = detector.detect(cv2.resize(frame, (768, 432)))
                n = 0 if faces is None else sum(1 for f in faces if f[3] >= 20)
                if first is None:
                    first = n
                if n >= 2:
                    frames.append(i)
            i += 1
    finally:
        cap.release()
    return {"first_faces": first or 0, "frames": frames}


if __name__ == "__main__":
    if sys.argv[1] == "--extra-people":
        print(json.dumps(extra_people(sys.argv[2])))
    elif sys.argv[1] == "--eyes":
        print(json.dumps(eye_crops(sys.argv[2], *map(float, sys.argv[3:5]))))
    elif sys.argv[1] == "--center":
        print(json.dumps(face_center(sys.argv[2])))
    elif sys.argv[1] == "--single":
        result = single_motion(sys.argv[2], *map(float, sys.argv[3:5]))
        if len(sys.argv) > 6:
            result.update(single_speech(sys.argv[2], sys.argv[5], float(sys.argv[3]), float(sys.argv[4]), float(sys.argv[6])))
        print(json.dumps(result))
    elif sys.argv[1] in ("--dialogue", "--speaker"):
        result = {}
        result["speaker"] = speaking_side(sys.argv[2], sys.argv[3], *map(float, sys.argv[4:7]), metrics=result)
        print(json.dumps(result) if sys.argv[1] == "--dialogue" else result["speaker"])
    else:
        frame = cv2.imdecode(np.fromfile(sys.argv[1], dtype=np.uint8), cv2.IMREAD_COLOR)
        print(head_side(frame) or "unknown")
