#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <process.h>

#include "runtime/control_pipe_reader.h"

#include <algorithm>
#include <utility>

namespace {

constexpr DWORD kControlReadChunkBytes = 16 * 1024;

class SignalEventOnExit {
 public:
  explicit SignalEventOnExit(HANDLE event_handle)
      : event_handle_(event_handle) {}
  ~SignalEventOnExit() {
    if (event_handle_ != nullptr) {
      SetEvent(event_handle_);
    }
  }
  SignalEventOnExit(const SignalEventOnExit&) = delete;
  SignalEventOnExit& operator=(const SignalEventOnExit&) = delete;

 private:
  HANDLE event_handle_ = nullptr;
};

}  // namespace

ControlPipeReader::ControlPipeReader(std::uintptr_t control_handle)
    : pipe_handle_(reinterpret_cast<HANDLE>(control_handle)) {}

ControlPipeReader::~ControlPipeReader() {
  Stop();
}

bool ControlPipeReader::HasHandle() const {
  return pipe_handle_.IsValid();
}

bool ControlPipeReader::Start(WakeCallback wake_callback) {
  if (!HasHandle() || started_) {
    return false;
  }
  wake_callback_ = std::move(wake_callback);
  stop_requested_.store(false, std::memory_order_release);
  nexus_web_helper::ScopedKernelHandle stopped_event(
      CreateEventW(nullptr, TRUE, FALSE, nullptr));
  if (!stopped_event.IsValid()) {
    wake_callback_ = WakeCallback();
    return false;
  }
  reader_stopped_event_ = std::move(stopped_event);
  unsigned thread_id = 0;
  const std::uintptr_t thread_handle = _beginthreadex(
      nullptr, 0, &ControlPipeReader::ReaderThreadMain, this, 0, &thread_id);
  if (thread_handle == 0) {
    reader_stopped_event_.Reset();
    wake_callback_ = WakeCallback();
    stop_requested_.store(true, std::memory_order_release);
    return false;
  }
  reader_thread_.Reset(reinterpret_cast<HANDLE>(thread_handle));
  reader_thread_id_ = thread_id;
  started_ = true;
  return true;
}

ControlPipeDrainResult ControlPipeReader::DrainLines() {
  ControlPipeDrainResult result;
  std::lock_guard<std::mutex> lock(mutex_);
  result.leased_bytes = buffer_.buffered_bytes() - buffer_.partial_bytes();
  result.leased_lines = buffer_.line_count();
  processing_bytes_ += result.leased_bytes;
  processing_lines_ += result.leased_lines;
  result.lines = buffer_.Drain(nexus_web_helper::ControlLineBuffer::Clock::now());
  if (buffer_.failed()) {
    read_failed_ = true;
    read_error_ = ERROR_INVALID_DATA;
  }
  result.pipe_closed = pipe_closed_;
  result.read_failed = read_failed_;
  result.read_error = read_error_;
  pipe_closed_ = false;
  read_failed_ = false;
  read_error_ = ERROR_SUCCESS;
  return result;
}

void ControlPipeReader::ReleaseLines(ControlPipeDrainResult& result) {
  {
    std::lock_guard<std::mutex> lock(mutex_);
    result.lines.clear();
    processing_bytes_ -= result.leased_bytes;
    processing_lines_ -= result.leased_lines;
    result.leased_bytes = result.leased_lines = 0;
  }
  capacity_available_.notify_all();
}

std::size_t ControlPipeReader::RetainedBytes() const {
  std::lock_guard<std::mutex> lock(mutex_);
  return processing_bytes_ + buffer_.buffered_bytes();
}

std::size_t ControlPipeReader::ReadAllowance() const {
  const auto bytes = processing_bytes_ + buffer_.buffered_bytes();
  const auto lines = processing_lines_ + buffer_.line_count();
  if (bytes >= nexus_web_helper::ControlLineBuffer::kMaxBytes || lines >= nexus_web_helper::ControlLineBuffer::kMaxLines) return 0;
  return std::min<std::size_t>({kControlReadChunkBytes, nexus_web_helper::ControlLineBuffer::kMaxBytes - bytes,
      nexus_web_helper::ControlLineBuffer::kMaxLines - lines});
}

bool ControlPipeReader::Stop() {
  stop_requested_.store(true, std::memory_order_release);
  capacity_available_.notify_all();
  if (reader_thread_.IsValid()) {
    if (reader_thread_id_ == GetCurrentThreadId()) {
      return false;
    }
    // CancelSynchronousIo can race the tiny interval before ReadFile enters the
    // kernel. Keep issuing cancellation while waiting on an event signaled by
    // the reader's scope guard; this covers both an already-blocked read and a
    // read that starts just after the first cancellation attempt.
    while (WaitForSingleObject(reader_stopped_event_.Get(), 10) ==
           WAIT_TIMEOUT) {
      CancelSynchronousIo(reader_thread_.Get());
    }
    WaitForSingleObject(reader_thread_.Get(), INFINITE);
    reader_thread_.Reset();
    reader_thread_id_ = 0;
  }
  // The synchronous read is no longer in flight after the reader thread exits,
  // so closing the pipe here cannot race it or be mistaken for I/O completion.
  pipe_handle_.Reset();
  reader_stopped_event_.Reset();
  wake_callback_ = WakeCallback();
  started_ = false;
  return true;
}

unsigned __stdcall ControlPipeReader::ReaderThreadMain(void* context) {
  ControlPipeReader* reader = static_cast<ControlPipeReader*>(context);
  try {
    reader->ReadLoop();
  } catch (...) {
    // _beginthreadex is a C ABI boundary. No C++ exception may escape it and
    // terminate the Helper; surface the failure through the normal drain path.
    reader->MarkUnexpectedThreadFailure();
  }
  return 0;
}

void ControlPipeReader::MarkUnexpectedThreadFailure() noexcept {
  try {
    WakeCallback callback;
    {
      std::lock_guard<std::mutex> lock(mutex_);
      read_failed_ = true;
      read_error_ = ERROR_UNHANDLED_EXCEPTION;
      callback = wake_callback_;
    }
    NotifyAvailable(std::move(callback));
  } catch (...) {
    // Last-resort exception firewall: this path already handles an unexpected
    // failure and cannot report another exception across _beginthreadex.
  }
}

void ControlPipeReader::ReadLoop() {
  SignalEventOnExit signal_stopped(reader_stopped_event_.Get());
  HANDLE handle = pipe_handle_.Get();
  char buffer[kControlReadChunkBytes];
  while (!stop_requested_.load(std::memory_order_acquire)) {
    DWORD allowance = 0;
    {
      std::unique_lock<std::mutex> lock(mutex_);
      capacity_available_.wait(lock, [this]() {
        return stop_requested_.load(std::memory_order_acquire) || buffer_.failed() || ReadAllowance() > 0;
      });
      if (stop_requested_.load(std::memory_order_acquire) || buffer_.failed()) return;
      allowance = static_cast<DWORD>(ReadAllowance());
    }
    DWORD read_count = 0;
    const BOOL ok = ReadFile(handle, buffer, allowance,
                             &read_count, nullptr);
    if (!ok) {
      MarkReadFinished(GetLastError());
      return;
    }
    if (read_count == 0) {
      MarkReadFinished(ERROR_BROKEN_PIPE);
      return;
    }
    AppendChunk(buffer, read_count);
  }
}

void ControlPipeReader::AppendChunk(const char* data, DWORD size) {
  WakeCallback callback;
  {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!buffer_.Append(data, size, nexus_web_helper::ControlLineBuffer::Clock::now())) {
      read_failed_ = true;
      read_error_ = ERROR_INVALID_DATA;
      stop_requested_.store(true, std::memory_order_release);
    }
    callback = wake_callback_;
  }
  NotifyAvailable(std::move(callback));
}

void ControlPipeReader::MarkReadFinished(DWORD error) {
  if (stop_requested_.load(std::memory_order_acquire) ||
      error == ERROR_OPERATION_ABORTED || error == ERROR_INVALID_HANDLE) {
    return;
  }
  WakeCallback callback;
  {
    std::lock_guard<std::mutex> lock(mutex_);
    if (error == ERROR_BROKEN_PIPE) {
      pipe_closed_ = true;
    } else {
      read_failed_ = true;
      read_error_ = error;
    }
    callback = wake_callback_;
  }
  NotifyAvailable(std::move(callback));
}

void ControlPipeReader::NotifyAvailable(WakeCallback callback) {
  if (callback) {
    callback();
  }
}
