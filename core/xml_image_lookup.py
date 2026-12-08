"""Locate and parse only the inspection XML needed by a report's image targets."""
from collections import defaultdict, deque
from dataclasses import asdict
from pathlib import PurePosixPath
import re
import stat

from config import IMAGE_EXTENSIONS
from core import nas
from core.bga_txt import unit_barcode
from core.cancellation import check_cancelled
from core.image_catalog import ImageCatalog
from core.ivs import find_ivs_files, paired_front_xml, paired_strip_barcode, parse_ivs_xml, read_inspection_barcode
from core.ivs_latest import epoch_key, select_latest
from core.models import DefectRecord, TrialContext
from core.nas import (
    find_fc_file, folder_index, iter_dirs, iter_lot_trials, list_lot_trials, load_valid_bundle_indexes, recent_dirs,
)
from core.rework_scope import cutoff
from core.utils import lot_from_strip_id
from core.xml_followup import image_records, source_image_code


_LIGHTING_STEM = re.compile(r"p(\d+)(?:_(sub[12]))?", re.IGNORECASE)
_LIGHTING_NUMBER = {"sub2": 0, "": 1, "sub1": 2}


def _validate_lot(model, lot):
    if any(not value or value in {'.', '..'} or '/' in value or '\\' in value for value in (model, lot)):
        raise ValueError('Invalid model or LOT')


def _original_lighting_groups(sftp, face_path, after):
    try:
        entries = sftp.listdir_attr(face_path)
    except (FileNotFoundError, PermissionError):
        return
    groups = defaultdict(dict)
    for entry in sorted(entries, key=lambda item: item.filename):
        if not stat.S_ISREG(entry.st_mode) or (after and (entry.st_mtime or 0) < after):
            continue
        name = PurePosixPath(entry.filename)
        match = _LIGHTING_STEM.fullmatch(name.stem)
        extension = name.suffix.lower()
        if not match or extension not in IMAGE_EXTENSIONS:
            continue
        pair = groups[match[1]]
        light = _LIGHTING_NUMBER[(match[2] or "").lower()]
        priority = IMAGE_EXTENSIONS.index(extension)
        if light not in pair or priority < pair[light][0]:
            pair[light] = (priority, f'{face_path}/{entry.filename}')
    for index, lights in sorted(groups.items(), key=lambda row: int(row[0])):
        if len(lights) == 3:
            yield index, [lights[number][1] for number in range(3)]


def _iter_original_face(sftp, model, lot, face, after, should_stop, progress):
    lot_key = lot.strip().upper().rstrip('-')
    for context in iter_lot_trials(model, lot, sftp, should_stop, newest_first=True):
        for folder in recent_dirs(sftp, context.path):
            check_cancelled(should_stop)
            if folder_index(folder) is None:
                continue
            progress(f'{lot} · {context.machine}/{context.trial}/{folder}')
            root = f'{context.path}/{folder}'
            directories = {name.casefold(): name for name in iter_dirs(sftp, root)}
            locations = []
            if unit := directories.get('unit'):
                unit_root = f'{root}/{unit}'
                locations.extend(('Unit', name[1:], f'{unit_root}/{name}') for name in iter_dirs(sftp, unit_root)
                                 if re.fullmatch(r'U\d+', name, re.IGNORECASE))
            if dummy := directories.get('dummy'):
                locations.append(('Dummy', '-1', f'{root}/{dummy}'))
            barcode = None
            for container, unit_idx, location in locations:
                check_cancelled(should_stop)
                sides = {name.upper(): name for name in iter_dirs(sftp, location)}
                if face not in sides:
                    continue
                for merge_index, paths in _original_lighting_groups(sftp, f'{location}/{sides[face]}', after):
                    if barcode is None:
                        front = find_fc_file(root, folder, sftp)
                        value = read_inspection_barcode(sftp, front, allow_full_read=True) if front else None
                        barcode = (value if value and lot_from_strip_id(value).rstrip('-') == lot_key
                                   else 'UNKNOWN')
                    yield DefectRecord(
                        strip_id=barcode, machine=context.machine, model=model, lot=lot, trial=context.trial,
                        strip_folder=folder, container=container, face=face, unit_idx=unit_idx,
                        img_merge_idx=merge_index, ivs_1='', code_main='', code_sub='', def_side=face,
                        strip_pt_x=0, strip_pt_y=0, img_pt_x=0, img_pt_y=0, source_xml='', images=paths,
                    )


def iter_original_image_sets(sftp, model, lot, scope, face, should_stop, progress):
    """Browse existing defect crops, alternating the requested sides."""
    _validate_lot(model, lot)
    sftp.should_stop = should_stop
    after = cutoff(scope)
    faces = (face,) if face in {'FC', 'BC'} else ('BC', 'FC')
    streams = deque(_iter_original_face(sftp, model, lot, side, after, should_stop, progress) for side in faces)
    while streams:
        stream = streams.popleft()
        record = next(stream, None)
        if record is not None:
            yield record
            streams.append(stream)


def _file_metadata(sftp, paths, after):
    files = {}
    for path in paths:
        try:
            metadata = sftp.metadata(path)
        except FileNotFoundError:
            continue
        stamp = metadata.st_mtime
        if not after or (stamp is not None and stamp >= after):
            files[path] = metadata
    return files


def _folder_barcodes(sftp, context, folder, files):
    by_barcode = defaultdict(list)
    unidentified = False
    strip_path = f'{context.path}/{folder}'
    known = {path: read_inspection_barcode(sftp, path, metadata) for path, metadata in files.items()}
    for path, barcode in known.items():
        barcode = barcode or paired_strip_barcode(sftp, strip_path, folder, path, known)
        if barcode:
            by_barcode[barcode].append(path)
        else:
            unidentified = True
    return by_barcode, unidentified


def iter_image_samples(sftp, model, lot, baseline, remaining_codes, should_stop, progress, *,
                       parse_xml=parse_ivs_xml, observe_xml=None):
    """Read original defect codes until the download quota is reached."""
    raw_code = source_image_code(baseline.get('raw_image_code'))
    if not remaining_codes or (raw_code and raw_code not in remaining_codes):
        return
    _validate_lot(model, lot)
    sftp.should_stop = should_stop
    sftp._dmt_lazy_images = True
    after = cutoff(baseline.get('scope', {}))
    lot_key = lot.strip().upper().rstrip('-')
    bga_targets = baseline.get('bga_unit_barcodes')

    def matches_barcode(barcode):
        if bga_targets is not None:
            return unit_barcode(lot, barcode) in bga_targets
        return lot_from_strip_id(barcode).rstrip('-') == lot_key

    for context in iter_lot_trials(model, lot, sftp, should_stop, newest_first=True):
        valid = load_valid_bundle_indexes(context.path, sftp) if bga_targets is None else None
        for folder in recent_dirs(sftp, context.path):
            check_cancelled(should_stop)
            index = folder_index(folder)
            if index is None:
                continue
            progress(f'{lot} · {context.machine}/{context.trial}/{folder}')
            discovered = find_ivs_files(f'{context.path}/{folder}', sftp)
            paths = discovered
            pairs = {}
            if valid is not None and index not in valid:
                # A named front file can verify the Strip for a read-only BC image request.
                pairs = {path: front for path in paths if (front := paired_front_xml(path, paths))}
                paths = pairs
            files = _file_metadata(sftp, paths, after)
            if observe_xml:
                observe_xml(discovered, files)
            for path in sorted(files, key=lambda path: (files[path].st_mtime or 0, path), reverse=True):
                front_barcode = None
                if path in pairs:
                    front_barcode = read_inspection_barcode(sftp, pairs[path], allow_full_read=True)
                    if not front_barcode or not matches_barcode(front_barcode):
                        continue
                if bga_targets is not None:
                    barcode = read_inspection_barcode(sftp, path, files[path])
                    if barcode and not matches_barcode(barcode):
                        continue
                records = parse_xml(path, sftp, context, folder, should_stop=should_stop,
                                    allowed_codes=remaining_codes, barcode_hint=front_barcode)
                for record in records:
                    if (matches_barcode(record.strip_id)
                            and (front_barcode is None or record.strip_id == front_barcode)):
                        yield record


def iter_verified_cached_samples(sftp, model, lot, baseline, candidates, remaining_codes, should_stop, progress,
                                 *, parse_xml=parse_ivs_xml):
    """Reuse cached XML paths, using the original ivs_1 rather than cached report labels."""
    after = cutoff(baseline.get('scope', {}))
    nas_root = PurePosixPath(nas.NAS_ROOT)
    machines = {machine.casefold() for machine in nas.MACHINES}
    target_assignments = baseline.get('image_assignments', {})
    visited = set()
    sftp._dmt_lazy_images = True
    for candidate in candidates:
        check_cancelled(should_stop)
        if candidate.ivs_1 not in remaining_codes:
            continue
        source = PurePosixPath(candidate.source_xml)
        if source in visited or '..' in source.parts:
            continue
        try:
            machine, source_model, source_lot, trial, folder, filename = source.relative_to(nas_root).parts
        except ValueError:
            continue
        if (machine.casefold() not in machines or source_model.casefold() != model.casefold()
                or source_lot.casefold() != lot.casefold() or '_ivs.xml' not in filename.lower()):
            continue
        visited.add(source)
        path = source.as_posix()
        if not _file_metadata(sftp, [path], after):
            continue
        progress(f'{lot} · {machine}/{trial}/{folder}')
        context = TrialContext(machine, model, lot, trial, source.parent.parent.as_posix())
        records = parse_xml(path, sftp, context, folder, should_stop=should_stop, allowed_codes=remaining_codes)
        matching_strips = {record.strip_id for record in records}
        assignments = {strip: target_assignments[strip] for strip in matching_strips if strip in target_assignments}
        sample = {**baseline, 'image_assignments': assignments}
        for record in image_records(sample, records, require_source_code=True):
            if record.ivs_1.upper() in remaining_codes:
                yield record


def lookup_images(sftp, model, lot, baseline, should_stop, progress):
    targets = set(baseline['image_assignments'])
    if not targets:
        return [], {'image_counts': {}, 'image_target_strips': 0}
    if any(not value or value in {'.', '..'} or '/' in value or '\\' in value for value in (model, lot)):
        raise ValueError('Invalid model or LOT')
    sftp.should_stop = should_stop
    sftp._dmt_lazy_images = True
    trials = list_lot_trials(model, lot, sftp, should_stop)
    after = cutoff(baseline['scope'])
    folders = []
    unidentified = 0
    for index, context in enumerate(trials):
        progress(index, len(trials), f'{lot} · {context.machine}/{context.trial}')
        valid = load_valid_bundle_indexes(context.path, sftp)
        if not valid:
            continue
        for folder in iter_dirs(sftp, context.path):
            check_cancelled(should_stop)
            if folder_index(folder) not in valid:
                continue
            root = f'{context.path}/{folder}'
            files = _file_metadata(sftp, find_ivs_files(root, sftp), after)
            if not files:
                if after:
                    continue
                fc = find_fc_file(root, folder, sftp)
                files = _file_metadata(sftp, [fc], after) if fc else {}
                if not files:
                    unidentified += 1
                    continue
            newest = max((meta.st_mtime for meta in files.values() if meta.st_mtime is not None),
                         default=float('-inf'))
            folders.append((newest, context, folder, files))

    events = []
    locations = defaultdict(list)
    latest_times = {}
    # Each group's maximum time bounds all its views. Once every target has a
    # time, groups strictly older than all targets cannot change their winner.
    for index, (newest, context, folder, files) in enumerate(sorted(folders, key=lambda row: row[0], reverse=True)):
        check_cancelled(should_stop)
        if len(latest_times) == len(targets) and newest < min(latest_times.values()):
            break
        progress(index, len(folders), f'{lot} · {context.machine}/{context.trial}/{folder}')
        by_barcode, missing = _folder_barcodes(sftp, context, folder, files)
        unidentified += missing
        for barcode in by_barcode.keys() & targets:
            for path in by_barcode[barcode]:
                stamp = files[path].st_mtime
                event = {'strip_id': barcode, 'machine': context.machine, 'trial': context.trial,
                         'strip_folder': folder, 'source_xml': path, 'source_mtime': stamp}
                events.append(event)
                if stamp is not None:
                    latest_times[barcode] = max(stamp, latest_times.get(barcode, stamp))
                if '_ivs.xml' in path.rsplit('/', 1)[-1].lower():
                    locations[barcode, epoch_key(event)].append((context, folder, path))
    _, selection = select_latest([], events)
    selected = selection['selected']
    # A file can contain split views for more than one target. Parse it just once.
    files = {(context.path, folder, path): (context, strip)
             for strip, head in selected.items() for context, folder, path in locations[strip, epoch_key(head)]}
    records = []
    for index, ((_, folder, path), (context, strip)) in enumerate(sorted(files.items())):
        progress(index + 1, len(files), f'{lot} · {context.machine}/{context.trial}/{folder}')
        for record in parse_ivs_xml(path, sftp, context, folder, should_stop=should_stop, barcode_hint=strip):
            head = selected.get(record.strip_id)
            if head and epoch_key(head) == (record.machine, record.trial, record.strip_folder):
                records.append(record)
    check_cancelled(should_stop)
    records = image_records(baseline, records)
    counts = dict.fromkeys(baseline['high'], 0)
    counts.update(ImageCatalog(records).counts())
    details = {
        'image_counts': counts,
        'image_target_strips': len(targets),
        'image_unmatched_strips': sorted(targets - {record.strip_id for record in records}),
        'image_unidentified_folders': unidentified,
        'scan_metrics': sftp.report(),
    }
    return [asdict(record) for record in records], details
