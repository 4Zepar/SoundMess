import os
import subprocess
from hashlib import sha256
from math import ceil, inf, isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.core.files.uploadedfile import TemporaryUploadedFile
from django.utils import timezone

from pc_store.models import Track


WAVEFORM_VERSION = 1
PEAK_COUNT = 256
SAMPLE_RATE = 8000
AUDIO_DEMUXERS = {'.mp3': 'mp3', '.wav': 'wav', '.ogg': 'ogg', '.m4a': 'mov'}
PEAK_KEY = 'lavfi.astats.Overall.Peak_level'


def waveform_for_upload(upload, duration):
    demuxer = AUDIO_DEMUXERS[Path(upload.name).suffix.lower()]
    if isinstance(upload, TemporaryUploadedFile):
        return decode_peaks(upload.temporary_file_path(), demuxer, duration)

    with TemporaryDirectory(prefix='soundmess-waveform-') as folder:
        path = Path(folder) / 'audio'
        with path.open('wb') as audio:
            for chunk in upload.chunks():
                audio.write(chunk)
        return decode_peaks(path, demuxer, duration)


def enqueue_waveform(track, duration):
    from .jobs import enqueue

    name = track.audio_file.name
    key = 'wave:' + sha256(f'{track.pk}:{name}'.encode()).hexdigest()
    enqueue(key, 'waveform', {'track': track.pk, 'file': name, 'duration': duration}, timezone.now())


def run_waveform_job(payload):
    candidates = Track.objects.filter(pk=payload['track'], audio_file=payload['file'], waveform_state='queued')
    track = candidates.first()
    if track is None:
        return
    try:
        path = Path(track.audio_file.path)
        peaks = decode_peaks(path, AUDIO_DEMUXERS[path.suffix.lower()], payload['duration'])
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        candidates.update(waveform_state='failed')
    else:
        candidates.update(waveform_peaks=peaks, waveform_version=WAVEFORM_VERSION, waveform_state='')


def decode_peaks(path, demuxer, duration):
    frames = max(1, ceil(duration * SAMPLE_RATE / PEAK_COUNT))
    duration_limit = ceil(duration) + 1
    filters = (
        f'aresample={SAMPLE_RATE},asetnsamples=n={frames}:p=0,'
        'astats=metadata=1:reset=1:measure_perchannel=none:measure_overall=Peak_level,'
        f'ametadata=mode=print:key={PEAK_KEY}:file=-'
    )
    environment = {name: os.environ[name] for name in (
        'PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR', 'LANG', 'LC_ALL',
    ) if name in os.environ}
    result = subprocess.run(
        [settings.SOUNDMESS_FFMPEG, '-nostdin', '-loglevel', 'error', '-xerror',
         '-threads', '1', '-filter_threads', '1', '-protocol_whitelist', 'file,pipe',
         '-f', demuxer, '-t', str(duration_limit), '-i', str(path),
         '-map', '0:a:0', '-af', filters, '-f', 'null', '-'],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding='ascii', check=True, timeout=30, env=environment,
    )
    levels = []
    for line in result.stdout.splitlines():
        key, _, value = line.partition('=')
        if key == PEAK_KEY:
            levels.append(float(value))
    if not levels or any(not isfinite(level) and level != -inf for level in levels):
        raise ValueError('Invalid audio peak levels')

    total = len(levels)
    count = min(PEAK_COUNT, total)
    maximum = max(levels)
    if maximum == -inf:
        return [0.0] * count
    peaks = []
    for index in range(count):
        start = index * total // count
        end = (index + 1) * total // count
        level = max(levels[start:end])
        peaks.append(round(10 ** ((level - maximum) / 20), 3))
    return peaks
