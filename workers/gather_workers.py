"""Gathering-related QThread workers."""
from __future__ import annotations
from core.i18n import _

import traceback
from collections import Counter
from pathlib import Path, PureWindowsPath

from PySide6.QtCore import QThread, Signal

from config import APP_SETTINGS
from core.models import GatherStrip
from core.gather import (
    GATHER_FILE_CACHE, GATHER_TXT_LIST_CACHE,
    parse_gather_file, cached_txt_files, find_parent_gather_hits,
    clone_gather_strip, unique_lines, build_gather_output, make_full_t_lines,
    gather_line_coords, coords_by_code,
)
from core.utils import lot_from_strip_id
from core.cancellation import OperationCancelled, check_cancelled


def _setting_text(key: str, default: str = "") -> str:
    value = APP_SETTINGS.value(key, default)
    return str(value) if value is not None else default


GATHERING_DEFAULTS = {
    "VRS": ("121-130", r"VRSData\ResultData\BDM_KINSUS\BDM_Backup"),
    "FVI": ("101-110", r"bdm_fkinsus\BDM_Backup"),
    "IVS": ("108", r"bdm_kinsus\BDM_BACKUP"),
    "AMI": ("", ""),
}


def gathering_path_settings(mode: str) -> tuple[str, str]:
    ip_mode = "VRS" if mode == "AMI" else mode
    return (
        _setting_text(f"gathering/{ip_mode}/ip", GATHERING_DEFAULTS[ip_mode][0]),
        _setting_text(f"gathering/{mode}/path", GATHERING_DEFAULTS[mode][1]),
    )


def validate_ami_path(ami: str, vrs: str, model: str) -> None:
    def resolve(template, mode):
        return PureWindowsPath(template.strip().replace("{model}", model).replace("{mode}", mode))

    ami_path = resolve(ami, "AMI")
    if not ami_path.parts or ami_path.anchor or ".." in ami_path.parts:
        raise ValueError(_("AMI 검색 경로에 공유 폴더명부터 입력하세요."))
    vrs_path = resolve(vrs, "VRS")
    if vrs_path.parts and (ami_path.is_relative_to(vrs_path) or vrs_path.is_relative_to(ami_path)):
        raise ValueError(_("AMI와 VRS의 검색 폴더가 서로 겹칩니다. 별도 폴더를 지정하세요."))


class GatheringWorker(QThread):
    progress = Signal(str)
    finished = Signal(list, str, dict)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(
        self,
        mode: str,
        ip_list_str: str,
        base_path_template: str,
        model: str,
        lot: str,
        x_count: int,
        y_count: int,
        allowance: int | None,
        fill_code: str,
        excluded_codes: set[str],
        excluded_strip_ids: set[str],
        skipdata_path: str = "",
        ski_path: str = "",
        lookback_days: int = 30,
        force_recollect: bool = False,
        rework_scope: dict | None = None,
    ):
        super().__init__()
        self.mode = mode
        self.ip_list_str = ip_list_str
        self.base_path_template = base_path_template
        self.model = model
        self.lot = lot
        self.x_count = x_count
        self.y_count = y_count
        self.allowance = allowance
        self.fill_code = fill_code
        self.excluded_codes = excluded_codes
        self.excluded_strip_ids = excluded_strip_ids
        self.skipdata_path = skipdata_path
        self.ski_path = ski_path
        self.lookback_days = min(30, max(1, int(lookback_days or 30)))
        self.force_recollect=bool(force_recollect)
        self._stop = False
        self.rework_scope = rework_scope
        self.dmt_progress = {'stage': '게더링 집계', 'value': 0, 'max': 0, 'detail': f'{mode} · {lot}'}

    def stop(self) -> None:
        self._stop = True

    def check_stop(self) -> None:
        if self._stop:
            raise OperationCancelled()

    def run(self) -> None:
        try:
            self.check_stop()
            from core.rework_scope import load as load_scope, cutoff, txt_timestamp
            scope = self.rework_scope if self.rework_scope is not None else load_scope(self.model, self.lot)
            start_timestamp = cutoff(scope)
            if scope.get('enabled'):
                self.progress.emit(_('저장된 재작업일 적용') + f": {scope['date']}")
            self.progress.emit(_('공정별 Strip 최신 TXT 적용'))
            latest_order = {}
            merged: dict[str, GatherStrip] = {}
            paths = self.build_paths()
            self.progress.emit(f"{self.mode} 검색 시작: {len(paths)}개 PC 경로")
            self.progress.emit(f"[SEARCH] " + (f"최근 {self.lookback_days}일" if self.lookback_days else "전체 기간") + " / 생성·수정 시각 기준 / LOT 공통 디스크 캐시 사용")
            search_stats = {}
            txt_counts = {}
            status: list[dict] = []
            parent_warnings: list[dict] = []
            strip_id_findings: list[dict] = []
            replaced_strip_count = 0
            duplicate_count = 0

            parsed_by_path: dict[Path, list[tuple[Path, GatherStrip]]] = {}

            from core.collection import enabled as collection_enabled,collect
            collection_report=None
            if collection_enabled():
                def native_progress(message):
                    self.dmt_progress={'stage':'LOT 인덱스 검증' if message.startswith('[INDEX]') else '호기 수집 및 검증',
                                       'value':0,'max':0,'detail':f'{self.mode} · {message}'}
                    self.progress.emit(message)
                parsed_by_path,collection_report=collect(paths,self.lookback_days,self.lot,self.mode,lambda:self._stop,native_progress,force=self.force_recollect,scope=scope)
                self.check_stop()
                strip_id_findings = collection_report.get('strip_id_findings', [])
                for host in collection_report['hosts']:
                    path=Path(host['path']);txt_counts[path]=host.get('found',0)
                    if host['state']!='complete' or not host.get('matched_strips'):
                        status.append({'path':str(path),'status':'수집 미완료' if host['state']!='complete' else '검색 완료 · LOT 기록 없음',
                                       'txt_files':host.get('found',0),'matched_strips':host.get('matched_strips',0)})
                search_stats={'disk_hits':sum(h.get('reused',0) for h in collection_report['hosts']),
                              'remote_reads':sum(h.get('found',0)-h.get('reused',0) for h in collection_report['hosts'])}
            else:
                for index, path in enumerate(paths, start=1):
                    self.check_stop()
                    if not path.exists():
                        self.progress.emit(f"[SKIP] 경로 없음: {path}")
                        status.append({"path": str(path), "status": _("경로 없음"), "txt_files": 0, "matched_strips": 0})
                        continue
                    self.progress.emit(f"[{index}/{len(paths)}] {path} TXT 검색")
                    txt_files = cached_txt_files(path, self.lookback_days, search_stats)
                    txt_counts[path] = len(txt_files)
                    direct_parent_hits = find_parent_gather_hits(path, self.lot, direct_only=True, lookback_days=self.lookback_days, stats=search_stats)
                    if direct_parent_hits:
                        parent_warnings.append({"path": str(path), "parent_hits": direct_parent_hits, "scope": _("1단계 상위 폴더")})
                        self.progress.emit(f"[게더링 누락 점검] 1단계 상위 폴더 TXT에서 LOT 데이터 발견: {path.parent}")
                        for hit in direct_parent_hits[:5]:
                            self.progress.emit(f"  - {hit}")
                    if not txt_files:
                        hits = direct_parent_hits or find_parent_gather_hits(path, self.lot, lookback_days=self.lookback_days, stats=search_stats)
                        if hits:
                            if not direct_parent_hits:
                                parent_warnings.append({"path": str(path), "parent_hits": hits, "scope": _("상위 경로")})
                            self.progress.emit(f"[게더링 확인] 지정 경로에는 TXT 없음, 상위 경로에서 LOT 데이터 발견: {path}")
                            for hit in hits[:5]:
                                self.progress.emit(f"  - {hit}")
                        else:
                            self.progress.emit(f"[NO DATA] TXT 없음: {path}")
                        status.append({"path": str(path), "status": _("TXT 없음"), "txt_files": 0, "matched_strips": 0})
                        continue

                    parsed_for_path = []
                    for txt_file in txt_files:
                        self.check_stop()
                        findings = []
                        try:
                            parsed = parse_gather_file(txt_file, self.lot, search_stats, latest_only=True,
                                                       strip_id_findings=findings)
                            if findings and start_timestamp:
                                first = next(iter(parsed.values()), None)
                                modified = first.source_mtime if first is not None else txt_file.stat().st_mtime
                                if txt_timestamp(txt_file, self.lot, modified)[0] < start_timestamp:
                                    findings = []
                        except Exception as exc:
                            self.progress.emit(f"파싱 실패: {txt_file} ({exc})")
                            continue
                        strip_id_findings.extend(dict(finding, process=self.mode) for finding in findings)
                        for strip_id, item in parsed.items():
                            parsed_for_path.append((txt_file, clone_gather_strip(item)))
                    parsed_by_path[path] = parsed_for_path
                    self.progress.emit(f"[CACHE] 메모리 재사용 {search_stats.get('memory_hits',0)} / 디스크 재사용 {search_stats.get('disk_hits',0)} / 새로 읽음 {search_stats.get('remote_reads',0)} / 기간 제외 {search_stats.get('old_skipped',0)}")

            for path in paths:
                self.check_stop()
                if path not in parsed_by_path:
                    continue
                
                txt_files_count = txt_counts.get(path, 0)
                matched_before = len(merged)
                replaced_before = replaced_strip_count
                
                for txt_file, candidate in parsed_by_path[path]:
                    self.check_stop()
                    original_mtime = candidate.source_mtime
                    candidate.source_mtime, _basis = txt_timestamp(txt_file, self.lot, original_mtime)
                    if start_timestamp and candidate.source_mtime < start_timestamp:
                        continue
                    key = candidate.strip_id.upper()
                    order = (candidate.source_mtime, original_mtime, str(txt_file).casefold(), candidate.source_order)
                    current = merged.get(key)
                    duplicate_count += candidate.replaced_count
                    if current is not None:
                        duplicate_count += 1
                        if order <= latest_order[key]:
                            current.replaced_count += candidate.replaced_count + 1
                            current.sources = unique_lines(current.sources + candidate.sources)
                            continue
                        candidate.sources = unique_lines(candidate.sources + current.sources)
                        candidate.replaced_count += current.replaced_count + 1
                        replaced_strip_count += 1
                    merged[key] = candidate
                    latest_order[key] = order
                matched_after = len(merged)
                matched_delta = matched_after - matched_before
                replaced_delta = replaced_strip_count - replaced_before
                status.append(
                    {
                        "path": str(path),
                        "status": ("OK" if matched_delta or replaced_delta else _("대상 LOT 데이터 없음"))
                        + (f" / 갱신 {replaced_delta}개" if replaced_delta else ""),
                        "txt_files": txt_files_count,
                        "matched_strips": matched_delta,
                    }
                )
                if not matched_delta and txt_files_count > 0:
                    self.progress.emit(f"[NO DATA] 대상 LOT 데이터 없음: {path} (TXT {txt_files_count}개)")

            final: list[GatherStrip] = []
            excluded_strip_count = 0
            discarded_strip_count = 0
            xout_counter: Counter[int] = Counter()

            for strip_id, item in merged.items():
                self.check_stop()
                if strip_id.upper() in self.excluded_strip_ids:
                    excluded_strip_count += 1
                    continue
                item.defect_lines = [line for line in item.defect_lines if line.split(",")[-1].strip() not in self.excluded_codes]
                if self.allowance is not None and len(item.defect_lines) > self.allowance:
                    discarded_strip_count += 1
                    item.defect_lines = make_full_t_lines(self.lot, item.strip_id, self.x_count, self.y_count, self.fill_code, item.defect_lines)
                    item.xout_applied = True
                xout_counter[len(item.defect_lines)] += 1
                final.append(item)

            output = build_gather_output(final, self.lot)
            summary = {
                "total_strips": len(final),
                "excluded_strip_count": excluded_strip_count,
                "discarded_strip_count": discarded_strip_count,
                "replaced_strip_count": replaced_strip_count,
                "auto_duplicate_selection_count": duplicate_count,
                "xout_distribution": dict(sorted(xout_counter.items())),
                "status": status,
                "collection": collection_report,
                "parent_warnings": parent_warnings,
                "strip_id_findings": strip_id_findings,
                "cache": {
                    **search_stats,
                    "file_entries": len(GATHER_FILE_CACHE),
                    "txt_list_entries": len(GATHER_TXT_LIST_CACHE),
                },
            }
            self.check_stop()
            self.finished.emit(final, output, summary)
        except OperationCancelled:
            self.progress.emit(_('수집 중지가 완료되었습니다.'))
            self.cancelled.emit()
        except Exception:
            if self._stop:
                self.cancelled.emit()
            else:
                self.failed.emit(traceback.format_exc())

    def build_paths(self) -> list[Path]:
        ips = self.parse_ips()
        if self.mode == "AMI":
            validate_ami_path(self.base_path_template, "", self.model)
            if not ips:
                raise ValueError(_("VRS 대상 IP를 입력하세요."))
        actual_sub_path = self.base_path_template.replace("{model}", self.model).replace("{mode}", self.mode).strip().strip("\\")
        paths: list[Path] = []
        for ip in ips:
            paths.append(Path(f"\\\\{ip}\\{actual_sub_path}"))
        return paths

    def parse_ips(self) -> list[str]:
        ips: list[str] = []
        for part in [p.strip() for p in self.ip_list_str.split(",") if p.strip()]:
            if "-" not in part:
                ips.append(part if "." in part else f"{self.default_ip_prefix()}{part}")
                continue
            start, end = [p.strip() for p in part.split("-", 1)]
            base_ip = self.default_ip_prefix()
            if "." in start:
                base_ip = ".".join(start.split(".")[:-1]) + "."
                start = start.split(".")[-1]
            if "." in end:
                end = end.split(".")[-1]
            for value in range(int(start), int(end) + 1):
                ips.append(f"{base_ip}{value}")
        return sorted(set(ips))

    def default_ip_prefix(self) -> str:
        return "192.168.0." if self.mode.upper() == "FVI" else "110.15.136."


class BgaTxtWorker(QThread):
    collected = Signal(dict)
    cancelled = Signal()
    failed = Signal(str)

    def __init__(self, paths, model, lot):
        super().__init__()
        self.paths, self.model, self.lot = paths, model, lot
        self._stop = False
        self.dmt_progress = {'stage': 'BGA TXT 집계', 'value': 0, 'max': 0, 'detail': f'{model} · {lot}'}

    def stop(self):
        self._stop = True

    def progress(self, detail):
        self.dmt_progress = {**self.dmt_progress, 'detail': detail}

    def run(self):
        from core.bga_txt import collect_unit_defects
        from core.collection import enabled

        try:
            if not enabled():
                raise RuntimeError(_('BGA TXT 집계에 DMT Studio 수집 엔진이 필요합니다.'))
            result = collect_unit_defects(self.paths, self.model, self.lot, lambda: self._stop, self.progress)
            check_cancelled(lambda: self._stop)
            self.collected.emit(result)
        except OperationCancelled:
            self.cancelled.emit()
        except Exception as error:
            self.failed.emit(str(error))

class StripGatherSearchThread(QThread):
    progress = Signal(str)
    finished = Signal(list)
    failed = Signal(str)

    def __init__(self, strip_id: str, model: str):
        super().__init__()
        self.strip_id = strip_id.strip().upper()
        self.model = model.strip()

    def build_paths(self, mode: str) -> list[Path]:
        ip_text, path_template = gathering_path_settings(mode)
        if mode == "AMI":
            if not path_template.strip():
                return []
            validate_ami_path(path_template, gathering_path_settings("VRS")[1], self.model)
        worker = GatheringWorker(
            mode,
            ip_text,
            path_template,
            self.model,
            lot_from_strip_id(self.strip_id),
            0,
            0,
            0,
            "170",
            set(),
            set(),
        )
        return worker.build_paths()

    def scan_txt_file(self, mode: str, txt_file: Path, scope: str) -> dict | None:
        try:
            parsed = parse_gather_file(txt_file, lot_from_strip_id(self.strip_id))
        except Exception as exc:
            return {"mode": mode, "scope": scope, "path": str(txt_file), "error": str(exc)}
        block = parsed.get(self.strip_id)
        if not block:
            return None
        return {
            "mode": mode,
            "scope": scope,
            "path": str(txt_file),
            "strip_id": self.strip_id,
            "defect_line_count": len(block.defect_lines),
            "coord_count": len(gather_line_coords(block.defect_lines)),
            "codes": {code: len(coords) for code, coords in sorted(coords_by_code(block.defect_lines).items())},
            "defect_lines": list(block.defect_lines[:200]),
        }

    def scan_path(self, mode: str, base_path: Path) -> list[dict]:
        results: list[dict] = []
        if not base_path.exists():
            results.append({"mode": mode, "scope": _("지정 경로"), "path": str(base_path), "error": _("경로 없음")})
            return results
        scopes = [(_("지정 경로"), base_path)]
        parent = base_path.parent
        if parent and parent != base_path:
            scopes.append((_("1단계 상위 폴더"), parent))
        seen_files: set[str] = set()
        for scope, path in scopes:
            try:
                txt_files = sorted(
                    path.rglob("*.txt") if scope == _("지정 경로") else path.glob("*.txt"),
                    key=lambda item: str(item),
                )
            except OSError as exc:
                results.append({"mode": mode, "scope": scope, "path": str(path), "error": str(exc)})
                continue
            for txt_file in txt_files:
                key = str(txt_file).upper()
                if key in seen_files:
                    continue
                seen_files.add(key)
                hit = self.scan_txt_file(mode, txt_file, scope)
                if hit:
                    results.append(hit)
        return results

    def run(self) -> None:
        try:
            all_results: list[dict] = []
            for mode in ("IVS", "VRS", "FVI", "AMI"):
                try:
                    paths = self.build_paths(mode)
                except ValueError as error:
                    all_results.append({"mode": mode, "scope": _("지정 경로"), "path": "", "error": str(error)})
                    continue
                if not paths:
                    continue
                self.progress.emit(f"[{mode}] {len(paths)}개 경로 검색")
                from core.collection import enabled,collect
                if enabled():
                    parsed,report=collect(paths,30,lot_from_strip_id(self.strip_id),mode,lambda:False,self.progress.emit)
                    for host in report['hosts']:
                        if host['state']!='complete':
                            messages=list(host.get('errors') or [])+[f"{e['path']}: {e['error']}" for e in host.get('parse_errors',[])]
                            all_results.append({'mode':mode,'scope':_('호기별 수집 검증'),'path':host['path'],'error':'\n'.join(messages) or _('수집 미완료')})
                    for items in parsed.values():
                        for source,block in items:
                            if block.strip_id.upper()!=self.strip_id:continue
                            all_results.append({'mode':mode,'scope':_('최근 30일 · 검증 원본'),'path':str(source),'strip_id':self.strip_id,
                                'defect_line_count':len(block.defect_lines),'coord_count':len(gather_line_coords(block.defect_lines)),
                                'codes':{code:len(coords) for code,coords in sorted(coords_by_code(block.defect_lines).items())},'defect_lines':block.defect_lines[:200]})
                else:
                    for path in paths:all_results.extend(self.scan_path(mode, path))
            self.finished.emit(all_results)
        except Exception:
            self.failed.emit(traceback.format_exc())
