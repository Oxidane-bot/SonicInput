"""重构后的转录服务 - 协调器模式

将原来的单一大类拆分为多个专职类的协调器。
职责单一，专注于组件协调而非具体实现。
"""

import threading
import time
from typing import Any, Callable, Dict, List, Optional

import numpy as np

from ...core.base.lifecycle_component import LifecycleComponent
from ...core.interfaces.speech import ISpeechService
from ...utils import WhisperLoadError, app_logger

# IConfigReloadable removed - using service rebuild pattern instead
from .config import ConfigKeys
from .events import Events
from .error_recovery_service import ErrorRecoveryService
from .model_manager import ModelManager
from .streaming_coordinator import StreamingCoordinator
from .task_queue_manager import TaskPriority, TaskQueueManager
from .transcription_core import TranscriptionCore


class RefactoredTranscriptionService(LifecycleComponent, ISpeechService):
    """重构后的转录服务（支持配置热重载）

    采用协调器模式，将原来的复杂功能拆分为多个专职组件：
    - TranscriptionCore: 纯转录功能
    - ModelManager: 模型生命周期管理
    - StreamingCoordinator: 流式转录协调
    - TaskQueueManager: 任务队列管理
    - ErrorRecoveryService: 错误恢复服务

    这个类主要负责组件间的协调和对外提供统一的API接口。
    """

    # Chunked 模式边界修复参数：
    # 1) 为每个后续块补充少量上一块尾部音频，缓解模型在块首丢字
    # 2) 合并分块文本时做边界去重，减少重叠上下文带来的重复文本
    _CHUNK_CONTEXT_OVERLAP_SECONDS = 0.6
    _TEXT_OVERLAP_MAX_CHARS = 60
    _TEXT_NORMALIZED_OVERLAP_MIN_CHARS = 8
    _CHUNK_RESULT_MIN_TIMEOUT_SECONDS = 30.0

    def __init__(self, speech_service_factory, event_service=None, config_service=None):
        """初始化重构后的转录服务

        Args:
            speech_service_factory: 语音服务工厂函数
            event_service: 事件服务（可选）
            config_service: 配置服务（可选）
        """
        super().__init__("TranscriptionService")
        self.event_service = event_service
        self.config_service = config_service

        app_logger.audio(
            "TranscriptionService __init__ called",
            {
                "has_config_service": config_service is not None,
                "config_service_type": type(config_service).__name__
                if config_service
                else "None",
            },
        )

        # 从配置读取流式模式
        streaming_mode = "chunked"  # 默认值
        if config_service:
            streaming_mode = config_service.get_setting(
                ConfigKeys.TRANSCRIPTION_LOCAL_STREAMING_MODE, "chunked"
            )
            app_logger.audio(
                "Reading streaming_mode from config",
                {
                    "streaming_mode": streaming_mode,
                    "config_key": ConfigKeys.TRANSCRIPTION_LOCAL_STREAMING_MODE,
                },
            )
        else:
            app_logger.audio(
                "No config_service provided, using default streaming_mode",
                {"streaming_mode": streaming_mode},
            )

        # 创建专职组件
        self.model_manager = ModelManager(speech_service_factory, event_service)
        self.transcription_core = None  # 将在model加载后创建
        self.streaming_coordinator = StreamingCoordinator(event_service, streaming_mode)
        self.task_queue_manager = TaskQueueManager(
            worker_count=1, event_service=event_service
        )
        self.error_recovery_service = ErrorRecoveryService(event_service)

        # 状态管理（LifecycleComponent 提供 _state，不需要 _is_started）
        self._service_lock = threading.RLock()
        self._streaming_chunk_prev_tail = np.array([], dtype=np.float32)

        # 注册任务处理器
        self._register_task_handlers()

        app_logger.audio(
            "RefactoredTranscriptionService initialized",
            {"streaming_mode": streaming_mode},
        )

    def _do_start(self) -> bool:
        """启动转录服务 - LifecycleComponent 实现

        Returns:
            True if start successful
        """
        with self._service_lock:
            try:
                # 启动各个组件
                self.model_manager.start()
                self.task_queue_manager.start()
                self.error_recovery_service.start()

                # 不再自动加载模型，由ApplicationOrchestrator根据配置决定是否加载
                # 这避免了冗余的模型加载

                # 创建转录核心（需要模型管理器启动并加载模型）
                whisper_engine = self.model_manager.get_whisper_engine()
                if whisper_engine:
                    try:
                        self.transcription_core = TranscriptionCore(whisper_engine)
                        app_logger.audio("Transcription core created successfully", {})
                    except Exception as e:
                        app_logger.error(
                            "Transcription core creation failed",
                            e,
                            context={
                                "error_type": "transcription_core_creation_failed"
                            },
                        )
                        self.transcription_core = None

                # 验证转录核心是否可用
                if not self.transcription_core:
                    app_logger.warning(
                        "Transcription core not available after startup",
                        context={
                            "whisper_engine_available": whisper_engine is not None,
                            "model_loaded": self.model_manager.is_model_loaded(),
                        },
                    )

                app_logger.audio(
                    "RefactoredTranscriptionService started",
                    {
                        "transcription_core_available": self.transcription_core
                        is not None
                    },
                )

                # 发送服务启动事件
                if self.event_service:
                    self.event_service.emit(
                        Events.TRANSCRIPTION_SERVICE_STARTED,
                        {
                            "transcription_core_available": self.transcription_core
                            is not None
                        },
                    )

                return True

            except Exception as e:
                app_logger.error(
                    "Transcription service start failed",
                    e,
                    context={"error_type": "transcription_service_start_failed"},
                )
                # LifecycleComponent will handle setting state to ERROR
                return False

    def _do_stop(self) -> bool:
        """停止转录服务 - LifecycleComponent 实现

        Returns:
            True if stop successful
        """
        with self._service_lock:
            try:
                # 停止流式转录 (LifecycleComponent)
                self.streaming_coordinator.stop()

                # 停止任务队列
                self.task_queue_manager.stop()

                # 停止模型管理器
                self.model_manager.stop()

                # 清理转录核心
                self.transcription_core = None

                # 停止错误恢复服务 (LifecycleComponent)
                self.error_recovery_service.stop()

                app_logger.audio("RefactoredTranscriptionService stopped", {})

                # 发送服务停止事件
                if self.event_service:
                    self.event_service.emit(Events.TRANSCRIPTION_SERVICE_STOPPED, {})

                return True

            except Exception as e:
                app_logger.error(
                    "Transcription service stop failed",
                    e,
                    context={"error_type": "transcription_service_stop_failed"},
                )
                return False

    def transcribe(
        self,
        audio_data: np.ndarray,
        language: Optional[str] = None,
        temperature: float = 0.0,
    ) -> Dict[str, Any]:
        """转录音频（同步）- ISpeechService 接口实现

        Args:
            audio_data: 音频数据
            language: 指定语言（可选）
            temperature: 温度参数

        Returns:
            转录结果字典
        """
        return self.transcribe_sync(audio_data, language, temperature)

    def transcribe_async(
        self,
        audio_data: np.ndarray,
        language: Optional[str] = None,
        temperature: float = 0.0,
        callback: Optional[Callable] = None,
        error_callback: Optional[Callable] = None,
    ) -> str:
        """转录音频（异步）- 保持向后兼容

        Args:
            audio_data: 音频数据
            language: 指定语言（可选）
            temperature: 温度参数
            callback: 成功回调函数
            error_callback: 错误回调函数

        Returns:
            任务ID
        """
        if not self.is_running:
            raise RuntimeError("Transcription service is not started")

        # 准备任务数据
        task_data = {
            "audio_data": audio_data,
            "language": language,
            "temperature": temperature,
        }

        # 提交任务
        task_id = self.task_queue_manager.submit_task(
            task_type="transcribe",
            data=task_data,
            priority=TaskPriority.NORMAL,
            callback=callback,
            error_callback=error_callback,
            timeout=120.0,  # 2分钟超时
            max_retries=2,
        )

        return task_id

    def transcribe_sync(
        self,
        audio_data: np.ndarray,
        language: Optional[str] = None,
        temperature: float = 0.0,
        emit_event: bool = False,
    ) -> Dict[str, Any]:
        """转录音频（同步）

        支持两种使用场景：
        1. 服务已启动（正常录音流程）
        2. 独立调用（retry、批量处理等，只要模型可用即可）

        Args:
            audio_data: 音频数据
            language: 指定语言（可选）
            temperature: 温度参数
            emit_event: 是否发送transcription_completed事件（默认False，避免触发AI处理流程）

        Returns:
            转录结果

        Raises:
            WhisperLoadError: 如果转录核心不可用
        """
        try:
            # 检查核心资源（而非服务状态）
            if not self.ensure_transcription_core():
                raise WhisperLoadError(
                    "Transcription core not available. "
                    "Please ensure the model is loaded or the service is started."
                )

            # 使用转录核心进行同步转录
            result = self.transcription_core.transcribe_audio(
                audio_data, language, temperature
            )

            if not result.get("success", True):
                error = RuntimeError(result.get("error", "Transcription failed"))
                result["error_result"] = self.error_recovery_service.handle_error(
                    error,
                    {
                        "operation": "transcribe_sync",
                        "audio_length": len(audio_data),
                        "language": language,
                        "temperature": temperature,
                    },
                )

            # 仅在明确要求时发送转录完成事件
            # 注意：retry等手动转录不应触发事件，避免与正常录音流程冲突
            if emit_event and self.event_service:
                self.event_service.emit(
                    "transcription_completed",
                    {
                        "result": result,
                        "text": result.get("text", ""),
                        "streaming_mode": "chunked",
                    },
                )

            return result

        except Exception as e:
            # 使用错误恢复服务处理错误
            error_result = self.error_recovery_service.handle_error(
                e,
                {
                    "operation": "transcribe_sync",
                    "audio_length": len(audio_data),
                    "language": language,
                    "temperature": temperature,
                },
            )

            # 转换为标准错误格式
            return {
                "success": False,
                "text": "",
                "error": str(e),
                "error_result": error_result,
            }

    def start_streaming(self) -> None:
        """开始流式转录模式"""
        if not self.is_running:
            raise RuntimeError("Transcription service is not started")

        self._streaming_chunk_prev_tail = np.array([], dtype=np.float32)
        self.streaming_coordinator.start_streaming()

        app_logger.audio("Streaming transcription started", {})

    def stop_streaming(self) -> Dict[str, Any]:
        """停止流式转录模式并处理所有待处理的块

        Returns:
            流式转录统计信息（包含text和stats字段）
        """
        streaming_mode = self.streaming_coordinator.get_streaming_mode()

        if streaming_mode == "realtime":
            # Realtime 模式：直接获取最终文本
            final_text = self.streaming_coordinator.get_realtime_text()

            app_logger.audio(
                "Getting realtime transcription text", {"text_length": len(final_text)}
            )

            # 停止流式模式
            stats = self.streaming_coordinator.stop_streaming()

            app_logger.audio("Realtime streaming stopped", stats)

            return {"text": final_text, "stats": stats}

        else:
            pending_chunks, completed_chunks = (
                self.streaming_coordinator.finish_chunk_input()
            )
            chunks_for_text = sorted(
                [*completed_chunks, *pending_chunks], key=lambda chunk: chunk.chunk_id
            )
            for index, chunk in enumerate(chunks_for_text):
                if not chunk.submitted and self.streaming_coordinator.claim_chunk(
                    chunk.chunk_id
                ):
                    previous = chunks_for_text[index - 1].audio_data if index else None
                    tail = (
                        self._extract_chunk_tail(
                            previous, self._get_chunk_overlap_samples()
                        )
                        if previous is not None
                        else None
                    )
                    self._submit_chunk(
                        chunk.chunk_id,
                        self._build_streaming_task_audio(chunk.audio_data, tail),
                    )

            timed_out_chunks = self._wait_for_chunk_results(pending_chunks)
            if timed_out_chunks:
                app_logger.audio(
                    "Chunks still pending after timeout",
                    {"chunk_ids": timed_out_chunks},
                )

            text_parts = []
            completed_count = 0

            for chunk in chunks_for_text:
                result = chunk.result_container
                if result.get("success"):
                    completed_count += 1
                    # 转录结果直接存储在顶层的 "text" 字段中
                    text = result.get("text", "")
                    if text:
                        text_parts.append(text.strip())

            transcribed_text = self._merge_chunk_texts_with_boundary_dedup(text_parts)

            app_logger.audio(
                "Extracted transcription text from chunks",
                {
                    "total_chunks": len(chunks_for_text),
                    "pending_chunks": len(pending_chunks),
                    "precompleted_chunks": len(completed_chunks),
                    "completed_chunks": completed_count,
                    "text_length": len(transcribed_text),
                },
            )

            # 停止流式模式
            stats = self.streaming_coordinator.stop_streaming()
            self._streaming_chunk_prev_tail = np.array([], dtype=np.float32)

            app_logger.audio("Streaming transcription stopped", stats)

            # 返回包含文本和统计信息的结果
            return {"text": transcribed_text, "stats": stats}

    def _wait_for_chunk_results(self, pending_chunk_refs: List[Any]) -> List[int]:
        """等待 chunk 结果并返回超时的 chunk_id 列表。

        以统一起点计算每个块的超时窗口，避免串行 wait 导致总等待时间按块数放大。
        """
        if not pending_chunk_refs:
            return []

        started_at = time.monotonic()
        # Await the earliest deadline first. All events share one start time;
        # later results may already be ready when an earlier chunk times out.
        deadlines = []
        for chunk in pending_chunk_refs:
            duration = getattr(chunk, "sample_count", len(chunk.audio_data)) / 16000
            timeout = max(self._CHUNK_RESULT_MIN_TIMEOUT_SECONDS, duration * 2.0)
            deadlines.append((timeout, duration, chunk))

        timed_out_chunks = []
        for timeout, duration, chunk in sorted(deadlines, key=lambda item: item[0]):
            remaining = max(0.0, started_at + timeout - time.monotonic())
            if not chunk.result_event.wait(remaining):
                timed_out_chunks.append(chunk.chunk_id)
                app_logger.audio(
                    "Chunk processing timeout",
                    {
                        "chunk_id": chunk.chunk_id,
                        "timeout": timeout,
                        "audio_duration": duration,
                    },
                )

        return timed_out_chunks

    def _merge_chunk_texts_with_boundary_dedup(self, text_parts: List[str]) -> str:
        """合并分块文本并进行边界去重。

        通过最长后缀-前缀匹配，尽量消除重叠上下文带来的重复文本。
        """
        merged = ""
        for raw_part in text_parts:
            part = raw_part.strip()
            if not part:
                continue

            if not merged:
                merged = part
                continue

            overlap = self._longest_suffix_prefix_overlap(
                merged, part, max_chars=self._TEXT_OVERLAP_MAX_CHARS
            )
            if overlap > 0:
                merged = merged + part[overlap:]
            else:
                normalized_skip = self._normalized_suffix_prefix_overlap_skip(
                    merged,
                    part,
                    max_chars=self._TEXT_OVERLAP_MAX_CHARS,
                    min_chars=self._TEXT_NORMALIZED_OVERLAP_MIN_CHARS,
                )
                if normalized_skip > 0:
                    merged = self._smart_concat_text(
                        merged, part[normalized_skip:].lstrip()
                    )
                else:
                    merged = self._smart_concat_text(merged, part)

        return merged.strip()

    @staticmethod
    def _longest_suffix_prefix_overlap(
        left_text: str, right_text: str, max_chars: int = 60
    ) -> int:
        """计算 left 后缀与 right 前缀的最大重叠长度。"""
        left = left_text.strip()
        right = right_text.strip()
        if not left or not right:
            return 0

        limit = min(len(left), len(right), max_chars)
        for overlap in range(limit, 0, -1):
            if left[-overlap:] == right[:overlap]:
                return overlap
        return 0

    @classmethod
    def _normalized_suffix_prefix_overlap_skip(
        cls,
        left_text: str,
        right_text: str,
        *,
        max_chars: int = 60,
        min_chars: int = 8,
    ) -> int:
        """在忽略空白和标点后，计算 right 前缀可安全跳过的原始字符数。"""
        left_normalized, _left_indices = cls._normalized_overlap_view(left_text)
        right_normalized, right_indices = cls._normalized_overlap_view(right_text)
        if not left_normalized or not right_normalized:
            return 0

        limit = min(len(left_normalized), len(right_normalized), max_chars)
        for overlap in range(limit, min_chars - 1, -1):
            if left_normalized[-overlap:] == right_normalized[:overlap]:
                return right_indices[overlap - 1] + 1
        return 0

    @staticmethod
    def _normalized_overlap_view(text: str) -> tuple[str, list[int]]:
        normalized_chars: list[str] = []
        raw_indices: list[int] = []
        for index, char in enumerate(str(text or "")):
            if char.isalnum():
                normalized_chars.append(char.lower())
                raw_indices.append(index)
        return ("".join(normalized_chars), raw_indices)

    @staticmethod
    def _smart_concat_text(left_text: str, right_text: str) -> str:
        """在无可识别重叠时，按最小规则拼接文本。"""
        if not left_text:
            return right_text
        if not right_text:
            return left_text

        if left_text[-1].isalnum() and right_text[0].isalnum():
            return f"{left_text} {right_text}"
        return f"{left_text}{right_text}"

    def add_streaming_chunk(self, audio_data: np.ndarray) -> int:
        """添加流式转录块

        Args:
            audio_data: 音频数据

        Returns:
            块ID
        """
        if not self.is_running:
            raise RuntimeError("Transcription service is not started")

        chunk_id = self.streaming_coordinator.add_streaming_chunk(
            audio_data, submitted=True
        )
        if chunk_id < 0:
            return chunk_id

        task_audio = self._build_streaming_task_audio(
            audio_data, self._streaming_chunk_prev_tail
        )
        self._streaming_chunk_prev_tail = self._extract_chunk_tail(
            audio_data, self._get_chunk_overlap_samples()
        )

        self._submit_chunk(chunk_id, task_audio)

        app_logger.audio(
            "Streaming chunk submitted for immediate transcription",
            {
                "chunk_id": chunk_id,
                "audio_length": len(audio_data),
                "task_audio_length": len(task_audio),
            },
        )

        return chunk_id

    def _submit_chunk(self, chunk_id: int, audio: np.ndarray) -> None:
        try:
            self.task_queue_manager.submit_task(
                task_type="process_streaming_chunk",
                data={"chunk_id": chunk_id, "audio_data": audio},
                priority=TaskPriority.HIGH,
                max_retries=0,
            )
        except Exception as exc:
            self.streaming_coordinator.complete_chunk(
                chunk_id, {"success": False, "text": "", "error": str(exc)}
            )
            raise

    def _get_chunk_overlap_samples(self) -> int:
        return int(self._CHUNK_CONTEXT_OVERLAP_SECONDS * 16000)

    def _extract_chunk_tail(
        self, audio_data: np.ndarray, overlap_samples: int
    ) -> np.ndarray:
        if overlap_samples <= 0 or len(audio_data) == 0:
            return np.array([], dtype=np.float32)
        if len(audio_data) > overlap_samples:
            return audio_data[-overlap_samples:].copy()
        return audio_data.copy()

    def _build_streaming_task_audio(
        self, audio_data: np.ndarray, prev_tail: Optional[np.ndarray]
    ) -> np.ndarray:
        overlap_samples = self._get_chunk_overlap_samples()
        if overlap_samples <= 0 or prev_tail is None or len(prev_tail) == 0:
            return audio_data
        return np.concatenate([prev_tail, audio_data], axis=0)

    def load_model_async(
        self,
        model_name: Optional[str] = None,
        timeout: int = 300,
        callback: Optional[Callable] = None,
        error_callback: Optional[Callable] = None,
        download_if_missing: bool = False,
    ) -> str:
        """加载模型（异步）

        Args:
            model_name: 模型名称（可选）
            timeout: 超时时间
            callback: 成功回调
            error_callback: 错误回调

        Returns:
            任务ID
        """
        # 提交模型加载任务
        task_id = self.task_queue_manager.submit_task(
            task_type="load_model",
            data={
                "model_name": model_name,
                "timeout": timeout,
                "download_if_missing": download_if_missing,
            },
            priority=TaskPriority.HIGH,
            callback=callback,
            error_callback=error_callback,
            timeout=float(timeout + 60),  # 额外60秒缓冲
            max_retries=1,
        )

        return task_id

    def reload_model(
        self,
        model_name: Optional[str] = None,
        use_gpu: Optional[bool] = None,
        callback: Optional[Callable] = None,
        error_callback: Optional[Callable] = None,
    ) -> str:
        """重新加载模型（异步）

        Args:
            model_name: 新模型名称（可选）
            use_gpu: 是否使用GPU（可选）
            callback: 成功回调
            error_callback: 错误回调

        Returns:
            任务ID
        """
        # 提交模型重载任务
        task_id = self.task_queue_manager.submit_task(
            task_type="reload_model",
            data={"model_name": model_name, "use_gpu": use_gpu},
            priority=TaskPriority.HIGH,
            callback=callback,
            error_callback=error_callback,
            timeout=600.0,  # 10分钟超时
            max_retries=1,
        )

        return task_id

    def is_ready(self) -> bool:
        """检查服务是否就绪

        Returns:
            True如果服务已启动且模型已加载
        """
        return (
            self.is_running
            and self.model_manager.is_model_loaded()
            and self.transcription_core is not None
        )

    def get_available_models_async(self) -> list:
        """获取可用模型列表（异步）

        Returns:
            模型名称列表
        """
        return self.model_manager.get_available_models()

    def _register_task_handlers(self) -> None:
        """注册任务处理器"""
        self.task_queue_manager.register_task_handler(
            "transcribe", self._handle_transcribe_task
        )

        self.task_queue_manager.register_task_handler(
            "load_model", self._handle_load_model_task
        )

        self.task_queue_manager.register_task_handler(
            "reload_model", self._handle_reload_model_task
        )

        # 流式转录处理器
        self.task_queue_manager.register_task_handler(
            "process_streaming_chunk", self._handle_streaming_chunk_task
        )

    def ensure_transcription_core(self) -> bool:
        """确保转录核心可用（支持独立调用场景）

        检查并尝试恢复转录核心资源。支持以下场景：
        1. 核心已存在 - 直接返回 True
        2. 核心丢失但模型可用 - 自动恢复（如热重载后）
        3. 模型未加载（本地提供商）- 自动加载模型然后创建核心
        4. 无法恢复 - 返回 False，记录详细诊断信息

        Returns:
            True如果转录核心可用，False表示无法恢复

        Usage:
            在独立调用场景（如 retry、测试）中使用此方法验证资源可用性，
            而不是检查服务生命周期状态（is_running）。
        """
        # 1. 核心已存在且底层引擎仍就绪
        if self.transcription_core:
            core_is_ready = getattr(self.transcription_core, "is_ready", None)
            if not callable(core_is_ready) or core_is_ready():
                return True
            self.transcription_core = None

        try:
            # 2. 尝试从已加载的引擎恢复
            whisper_engine = self.model_manager.get_whisper_engine()
            if whisper_engine:
                self.transcription_core = TranscriptionCore(whisper_engine)
                app_logger.audio(
                    "Transcription core recreated successfully",
                    {"context": "ensure_transcription_core"},
                )
                return True

            # 3. 模型未加载，尝试自动加载（仅本地提供商）
            if self.config_service:
                provider = self.config_service.get_setting(
                    "transcription.provider", "local"
                )
                if provider == "local":
                    app_logger.audio(
                        "Model not loaded, attempting auto-load for retry",
                        {"provider": provider},
                    )
                    # 尝试加载模型
                    if self.model_manager.load_model():
                        whisper_engine = self.model_manager.get_whisper_engine()
                        if whisper_engine:
                            self.transcription_core = TranscriptionCore(whisper_engine)
                            app_logger.audio(
                                "Model auto-loaded for retry, transcription core created",
                                {"context": "ensure_transcription_core"},
                            )
                            return True

            # 4. 无法恢复 - 记录详细诊断信息
            app_logger.warning(
                "Cannot recreate transcription core: whisper engine unavailable",
                context={
                    "is_running": self.is_running,
                    "has_model_manager": self.model_manager is not None,
                    "model_loaded": self.model_manager.is_model_loaded()
                    if self.model_manager
                    else False,
                },
            )
            return False

        except Exception as e:
            app_logger.error(
                "Transcription core recreation failed",
                e,
                context={"error_type": "transcription_core_recreation_failed"},
            )
            return False

    def _handle_transcribe_task(self, task_data: Dict[str, Any]) -> Dict[str, Any]:
        """处理转录任务

        Args:
            task_data: 任务数据

        Returns:
            转录结果
        """
        audio_data = task_data["audio_data"]
        language = task_data.get("language")
        temperature = task_data.get("temperature", 0.0)

        # 尝试确保转录核心可用
        if not self.ensure_transcription_core():
            # 提供详细的错误信息帮助诊断
            error_info = {
                "service_started": self.is_running,
                "model_loaded": self.model_manager.is_model_loaded()
                if self.model_manager
                else False,
                "whisper_engine_available": self.model_manager.get_whisper_engine()
                is not None
                if self.model_manager
                else False,
            }
            app_logger.error(
                "Transcription core not available",
                Exception("Transcription core not available"),
                context=error_info,
                component="transcribe_task_failed",
            )
            raise WhisperLoadError("Transcription core not available")

        try:
            return self.transcription_core.transcribe_audio(
                audio_data, language, temperature
            )
        except Exception as e:
            app_logger.error(
                "Transcription core transcription failed",
                e,
                context={
                    "audio_length": len(audio_data),
                    "language": language,
                    "temperature": temperature,
                },
            )
            raise

    def _handle_load_model_task(self, task_data: Dict[str, Any]) -> Dict[str, Any]:
        """处理模型加载任务

        Args:
            task_data: 任务数据

        Returns:
            加载结果
        """
        model_name = task_data.get("model_name")
        timeout = task_data.get("timeout", 300)
        download_if_missing = task_data.get("download_if_missing", False)

        success = self.model_manager.load_model(
            model_name, timeout, download_if_missing=download_if_missing
        )

        if success:
            # 更新转录核心
            whisper_engine = self.model_manager.get_whisper_engine()
            if whisper_engine:
                self.transcription_core = TranscriptionCore(whisper_engine)

        return {
            "success": success,
            "model_name": model_name,
            "model_info": self.model_manager.get_model_info(),
        }

    def _handle_reload_model_task(self, task_data: Dict[str, Any]) -> Dict[str, Any]:
        """处理模型重载任务

        Args:
            task_data: 任务数据

        Returns:
            重载结果
        """
        model_name = task_data.get("model_name")
        use_gpu = task_data.get("use_gpu")

        success = self.model_manager.reload_model(model_name, use_gpu)

        if success:
            # 更新转录核心
            whisper_engine = self.model_manager.get_whisper_engine()
            if whisper_engine:
                self.transcription_core = TranscriptionCore(whisper_engine)

        return {
            "success": success,
            "model_name": model_name,
            "use_gpu": use_gpu,
            "model_info": self.model_manager.get_model_info(),
        }

    def _handle_streaming_chunk_task(self, task_data: Dict[str, Any]) -> Dict[str, Any]:
        """处理流式转录块任务

        Args:
            task_data: 任务数据

        Returns:
            处理结果
        """
        chunk_id = task_data["chunk_id"]
        audio_data = task_data["audio_data"]

        if not self.transcription_core:
            # 提供详细的错误信息帮助诊断
            error_info = {
                "service_started": self.is_running,
                "model_loaded": self.model_manager.is_model_loaded()
                if self.model_manager
                else False,
                "whisper_engine_available": self.model_manager.get_whisper_engine()
                is not None
                if self.model_manager
                else False,
                "chunk_id": chunk_id,
            }
            app_logger.error(
                "Transcription core not available for streaming chunk",
                Exception("Transcription core not available for streaming chunk"),
                context=error_info,
                component="streaming_chunk_failed",
            )

            error_result = {
                "success": False,
                "error": "Transcription core not available",
            }
            self.streaming_coordinator.complete_chunk(chunk_id, error_result)
            return error_result

        try:
            # 转录音频块
            result = self.transcription_core.transcribe_audio(audio_data)

            # 完成流式块
            self.streaming_coordinator.complete_chunk(chunk_id, result)

            return result

        except Exception as e:
            # 标记块为失败
            error_result = {"success": False, "error": str(e)}
            self.streaming_coordinator.complete_chunk(chunk_id, error_result)

            app_logger.error(
                "Streaming chunk transcription failed",
                e,
                context={"chunk_id": chunk_id, "audio_length": len(audio_data)},
            )

            raise

    def start_streaming_processing(self) -> None:
        """开始处理当前待处理的流式转录块。

        该方法会扫描 ``StreamingCoordinator`` 中尚未完成的块，
        并逐个提交 ``process_streaming_chunk`` 任务到队列中。
        """
        if not self.is_running:
            raise RuntimeError("Transcription service is not started")

        pending_chunks = self.streaming_coordinator.get_pending_chunks()
        if not pending_chunks:
            app_logger.audio("No pending streaming chunks to process", {})
            return

        submitted_count = 0
        for chunk in pending_chunks:
            if (
                chunk.result_event.is_set()
                or not self.streaming_coordinator.claim_chunk(chunk.chunk_id)
            ):
                continue
            self._submit_chunk(chunk.chunk_id, chunk.audio_data)
            submitted_count += 1

        app_logger.audio(
            "Submitted pending streaming chunks for processing",
            {
                "pending_count": len(pending_chunks),
                "submitted_count": submitted_count,
            },
        )

    def cleanup(self) -> None:
        """清理资源 - 向后兼容方法，内部调用 stop()"""
        self.stop()

    # Backward compatibility properties - 这些属性用于UI显示
    @property
    def model_name(self) -> str:
        """获取当前模型名称 - 向后兼容性"""
        if self.model_manager and hasattr(self.model_manager, "_current_model_name"):
            return self.model_manager._current_model_name or "Unknown"
        return "Unknown"

    @property
    def device(self) -> str:
        """获取当前设备 - 向后兼容性"""
        if self.model_manager:
            whisper_engine = self.model_manager.get_whisper_engine()
            if whisper_engine and hasattr(whisper_engine, "device"):
                return getattr(whisper_engine, "device", "Unknown")
        return "Unknown"

    def get_model_info(self) -> Dict[str, Any]:
        """获取模型信息 - 向后兼容性"""
        if self.model_manager:
            return self.model_manager.get_model_info()
        return {
            "model_name": self.model_name,
            "device": self.device,
            "is_loaded": False,
            "use_gpu": False,
        }

    # ISpeechService interface implementation (同步版本)
    # 这些方法符合 ISpeechService 接口要求，用于兼容性
    # 推荐使用带 _async 后缀的异步版本以获得更好的性能

    def load_model(
        self,
        model_name: Optional[str] = None,
        download_if_missing: bool = False,
    ) -> bool:
        """加载模型（同步阻塞）- ISpeechService 接口实现

        注意：这是同步阻塞调用，推荐使用 load_model_async() 异步版本

        Args:
            model_name: 模型名称，None 表示使用当前配置的模型
            download_if_missing: 缺少模型文件时是否允许下载

        Returns:
            是否加载成功
        """
        if not self.is_running:
            raise RuntimeError("Transcription service is not started")

        return self.model_manager.load_model(
            model_name,
            download_if_missing=download_if_missing,
        )

    def unload_model(self) -> None:
        """卸载模型（同步）- ISpeechService 接口实现"""
        if self.model_manager:
            self.model_manager.unload_model()
            self.transcription_core = None

    def get_available_models(self) -> List[str]:
        """获取可用模型列表 - ISpeechService 接口实现

        Returns:
            模型名称列表
        """
        if self.model_manager:
            return self.model_manager.get_available_models()
        return []

    @property
    def is_model_loaded(self) -> bool:
        """模型是否已加载 - ISpeechService 接口的属性实现

        Returns:
            True 如果模型已加载
        """
        if self.model_manager:
            return self.model_manager.is_model_loaded()
        return False

    # ==================== IConfigReloadable 接口实现 ====================

    def get_config_dependencies(self) -> List[str]:
        """声明此服务依赖的配置键

        Returns:
            配置键列表
        """
        return [
            "transcription.provider",
            "transcription.local.model",
            "transcription.local.language",
            "transcription.local.auto_load",
            "transcription.local.streaming_mode",
            "transcription.groq.api_key",
            "transcription.groq.model",
            "transcription.groq.base_url",
            "transcription.siliconflow.api_key",
            "transcription.siliconflow.model",
            "transcription.siliconflow.base_url",
            "transcription.qwen.api_key",
            "transcription.qwen.model",
            "transcription.qwen.base_url",
            "transcription.qwen.enable_itn",
        ]
