import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from sonicinput.core.base.lifecycle_component import ComponentState
from sonicinput.core.services.streaming_coordinator import StreamingCoordinator
from sonicinput.core.services.transcription_service_refactored import (
    RefactoredTranscriptionService,
)


def _make_service() -> RefactoredTranscriptionService:
    service = RefactoredTranscriptionService.__new__(RefactoredTranscriptionService)
    service._state = ComponentState.RUNNING
    service.streaming_coordinator = StreamingCoordinator()
    service.task_queue_manager = Mock()
    service.start_streaming()
    return service


def _complete_on_submit(service, texts):
    def finish(*, data, **kwargs):
        service.streaming_coordinator.complete_chunk(
            data["chunk_id"], {"success": True, "text": next(texts)}
        )

    service.task_queue_manager.submit_task.side_effect = finish


def test_stop_streaming_chunked_adds_context_overlap_and_dedupes_text() -> None:
    service = _make_service()
    chunk1_audio = np.array([1.0, 2.0, 3.0], dtype=np.float32)
    chunk2_audio = np.array([4.0, 5.0], dtype=np.float32)
    service.streaming_coordinator.add_streaming_chunk(chunk1_audio)
    service.streaming_coordinator.add_streaming_chunk(chunk2_audio)
    _complete_on_submit(service, iter(["你好世界", "世界和平"]))

    result = service.stop_streaming()

    assert result["text"] == "你好世界和平"
    assert service.task_queue_manager.submit_task.call_count == 2

    first_call_data = service.task_queue_manager.submit_task.call_args_list[0].kwargs[
        "data"
    ]
    second_call_data = service.task_queue_manager.submit_task.call_args_list[1].kwargs[
        "data"
    ]

    assert np.array_equal(first_call_data["audio_data"], chunk1_audio)
    assert np.array_equal(
        second_call_data["audio_data"], np.concatenate([chunk1_audio, chunk2_audio])
    )


def test_stop_streaming_chunked_includes_chunks_completed_before_stop() -> None:
    service = _make_service()
    coordinator = service.streaming_coordinator
    for n, text in enumerate(["第一段。", "第二段。"]):
        chunk_id = coordinator.add_streaming_chunk(np.array([n + 1], dtype=np.float32))
        coordinator.complete_chunk(chunk_id, {"success": True, "text": text})
    coordinator.add_streaming_chunk(np.array([3.0], dtype=np.float32))
    _complete_on_submit(service, iter(["第三段。"]))

    result = service.stop_streaming()

    assert result["text"] == "第一段。第二段。第三段。"
    assert service.task_queue_manager.submit_task.call_count == 1
    submitted_data = service.task_queue_manager.submit_task.call_args.kwargs["data"]
    assert submitted_data["chunk_id"] == 2


def test_merge_chunk_texts_with_boundary_dedup_handles_overlap_and_plain_concat() -> (
    None
):
    service = RefactoredTranscriptionService.__new__(RefactoredTranscriptionService)
    service._TEXT_OVERLAP_MAX_CHARS = 60
    service._TEXT_NORMALIZED_OVERLAP_MIN_CHARS = 8

    merged_overlap = service._merge_chunk_texts_with_boundary_dedup(
        ["abc123", "123xyz"]
    )
    assert merged_overlap == "abc123xyz"

    merged_plain = service._merge_chunk_texts_with_boundary_dedup(["hello", "world"])
    assert merged_plain == "hello world"

    merged_normalized = service._merge_chunk_texts_with_boundary_dedup(
        [
            "reference 的这些东西",
            "reference的这些东西 你就不需要提取出来",
        ]
    )
    assert merged_normalized == "reference 的这些东西 你就不需要提取出来"


def test_normalized_suffix_prefix_overlap_skip_ignores_spacing_and_punctuation() -> (
    None
):
    service = RefactoredTranscriptionService.__new__(RefactoredTranscriptionService)

    skip = service._normalized_suffix_prefix_overlap_skip(
        "review agent 的边界",
        "review agent的边界，然后再跑回归",
        max_chars=60,
        min_chars=8,
    )

    assert skip == len("review agent的边界")


def test_wait_for_chunk_results_uses_shared_timeout_budget() -> None:
    service = RefactoredTranscriptionService.__new__(RefactoredTranscriptionService)
    service._CHUNK_RESULT_MIN_TIMEOUT_SECONDS = 0.05

    chunk1 = SimpleNamespace(
        chunk_id=0,
        audio_data=np.array([1.0], dtype=np.float32),
        result_event=threading.Event(),
    )
    chunk2 = SimpleNamespace(
        chunk_id=1,
        audio_data=np.array([2.0], dtype=np.float32),
        result_event=threading.Event(),
    )

    started = time.perf_counter()
    timed_out = service._wait_for_chunk_results([chunk1, chunk2])
    elapsed = time.perf_counter() - started

    assert sorted(timed_out) == [0, 1]
    # 若按串行超时，耗时会接近 0.10s；共享预算应明显低于该值
    assert elapsed < 0.085


def test_add_streaming_chunk_submits_immediate_transcription_task() -> None:
    service = RefactoredTranscriptionService.__new__(RefactoredTranscriptionService)
    service._state = ComponentState.RUNNING
    service._CHUNK_CONTEXT_OVERLAP_SECONDS = 0.6
    service._streaming_chunk_prev_tail = np.array([8.0, 9.0], dtype=np.float32)
    service.task_queue_manager = Mock()
    service.streaming_coordinator = Mock()
    service.streaming_coordinator.add_streaming_chunk.return_value = 7

    audio = np.array([1.0, 2.0, 3.0], dtype=np.float32)

    chunk_id = service.add_streaming_chunk(audio)

    assert chunk_id == 7
    submitted = service.task_queue_manager.submit_task.call_args.kwargs
    assert submitted["task_type"] == "process_streaming_chunk"
    assert submitted["priority"].name == "HIGH"
    assert submitted["data"]["chunk_id"] == 7
    assert np.array_equal(
        submitted["data"]["audio_data"],
        np.array([8.0, 9.0, 1.0, 2.0, 3.0], dtype=np.float32),
    )
    assert np.array_equal(service._streaming_chunk_prev_tail, audio)


def test_stop_waits_for_inflight_result_without_resubmitting_or_polling() -> None:
    service = _make_service()
    coordinator = service.streaming_coordinator
    audio = np.zeros(30 * 16000, dtype=np.float32)
    chunk_id = service.add_streaming_chunk(audio)
    (chunk,) = coordinator.get_pending_chunks()
    assert chunk.audio_data.nbytes == 0
    assert chunk.sample_count == len(audio)
    assert service._streaming_chunk_prev_tail.nbytes == 9600 * 4
    service.start_streaming_processing()

    def finish(timeout):
        assert 59 < timeout <= 60
        assert coordinator.add_streaming_chunk(audio) == -1
        coordinator.complete_chunk(chunk_id, {"success": True, "text": "结果"})
        return True

    chunk.result_event.wait = Mock(side_effect=finish)
    assert service.stop_streaming()["text"] == "结果"
    chunk.result_event.wait.assert_called_once()
    service.task_queue_manager.submit_task.assert_called_once()


def test_stale_result_cannot_complete_next_recording() -> None:
    service = _make_service()
    coordinator = service.streaming_coordinator
    audio = np.ones(100, dtype=np.float32)
    old_id = service.add_streaming_chunk(audio)
    coordinator.stop_streaming()
    service.start_streaming()
    new_id = service.add_streaming_chunk(audio)
    coordinator.complete_chunk(old_id, {"success": True, "text": "旧"})
    assert len(coordinator.get_pending_chunks()) == 1
    coordinator.complete_chunk(new_id, {"success": True, "text": "新"})
    assert service.stop_streaming()["text"] == "新"


def test_failed_submission_signals_completion() -> None:
    service = _make_service()
    service.task_queue_manager.submit_task.side_effect = RuntimeError("queue full")
    with pytest.raises(RuntimeError, match="queue full"):
        service.add_streaming_chunk(np.ones(10, dtype=np.float32))
    assert not service.streaming_coordinator.get_pending_chunks()
    assert service.stop_streaming()["stats"]["failed_chunks"] == 1
