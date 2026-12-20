"""GetText callback for the Windows TSF TextStore."""

from __future__ import annotations

import ctypes
from ctypes import POINTER, c_void_p

from .tsf_com import (
    write_long as _write_long,
)
from .tsf_com import (
    write_ulong as _write_ulong,
)
from .tsf_text_store_state import (
    _invalid_get_text_args,
    _normalize_text_range,
    _project_get_text_span,
    _TextStoreStateBase,
    _write_wstring,
)
from .tsf_types import (
    E_INVALIDARG as _E_INVALIDARG,
)
from .tsf_types import (
    S_OK as _S_OK,
)
from .tsf_types import (
    TS_E_INVALIDPOS as _TS_E_INVALIDPOS,
)
from .tsf_types import (
    TS_E_NOLOCK as _TS_E_NOLOCK,
)
from .tsf_types import (
    TS_RT_PLAIN as _TS_RT_PLAIN,
)
from .tsf_types import (
    TS_RUNINFO as _TS_RUNINFO,
)
from .tsf_types import (
    ULONG as _ULONG,
)
from .tsf_types import (
    hresult as _hresult,
)


class _TextStoreGetTextMixin(_TextStoreStateBase):
    def _get_text(
        self,
        _: c_void_p,
        acp_start: int,
        acp_end: int,
        pch_plain: c_void_p,
        cch_plain_req: int,
        pcch_plain_ret: c_void_p,
        prg_run_info: c_void_p,
        c_run_info_req: int,
        pc_run_info_ret: c_void_p,
        pacp_next: c_void_p,
    ) -> int:
        if not self._has_read_lock():
            return _hresult(_TS_E_NOLOCK)
        plain_capacity, run_info_capacity = int(cch_plain_req), int(c_run_info_req)
        if _invalid_get_text_args(
            pch_plain=pch_plain,
            plain_capacity=plain_capacity,
            pcch_plain_ret=pcch_plain_ret,
            prg_run_info=prg_run_info,
            run_info_capacity=run_info_capacity,
            pc_run_info_ret=pc_run_info_ret,
            pacp_next=pacp_next,
        ):
            return _hresult(_E_INVALIDARG)
        snapshot = self._snapshot()
        encoded = snapshot.text.encode("utf-16-le", errors="surrogatepass")
        normalized = _normalize_text_range(start=int(acp_start), end=int(acp_end), text_len=len(encoded) // 2)
        if normalized is None:
            return _hresult(_TS_E_INVALIDPOS)
        start, end = normalized
        has_plain_buffer = bool(pch_plain and plain_capacity > 0)
        has_run_info_buffer = bool(prg_run_info and run_info_capacity > 0)
        result_start, result_end = _project_get_text_span(
            start=start,
            end=end,
            has_plain_buffer=has_plain_buffer,
            plain_capacity=plain_capacity,
            has_run_info_buffer=has_run_info_buffer,
        )
        text = encoded[result_start * 2 : result_end * 2].decode("utf-16-le", errors="surrogatepass")
        written = 0
        if has_plain_buffer:
            written = _write_wstring(pch_plain, text, capacity=plain_capacity)
        _write_ulong(pcch_plain_ret, written)
        if has_run_info_buffer:
            run_ptr = ctypes.cast(prg_run_info, POINTER(_TS_RUNINFO))
            run_ptr[0].uCount = _ULONG(result_end - result_start)
            run_ptr[0].type = _TS_RT_PLAIN
            _write_ulong(pc_run_info_ret, 1 if text else 0)
        else:
            _write_ulong(pc_run_info_ret, 0)
        _write_long(pacp_next, result_end)
        return _hresult(_S_OK)


__all__ = ["_TextStoreGetTextMixin"]
