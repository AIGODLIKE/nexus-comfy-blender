#ifndef NEXUS_WEB_UI_RUNTIME_CONTROL_PIPE_READER_H_
#define NEXUS_WEB_UI_RUNTIME_CONTROL_PIPE_READER_H_

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <atomic>
#include <cstdint>
#include <functional>
#include <mutex>
#include <condition_variable>
#include <string>
#include <vector>

#include "win/scoped_resources.h"
#include "common/contract/control_buffer.h"

struct ControlPipeDrainResult {
  std::vector<std::string> lines;
  bool pipe_closed = false;
  bool read_failed = false;
  DWORD read_error = ERROR_SUCCESS;
  std::size_t leased_bytes = 0, leased_lines = 0;
};

class ControlPipeReader {
 public:
  using WakeCallback = std::function<void()>;

  explicit ControlPipeReader(std::uintptr_t control_handle);
  ~ControlPipeReader();

  bool HasHandle() const;
  bool Start(WakeCallback wake_callback);
  ControlPipeDrainResult DrainLines();
  void ReleaseLines(ControlPipeDrainResult& result);
  std::size_t RetainedBytes() const;
  bool Stop();

 private:
  static unsigned __stdcall ReaderThreadMain(void* context);
  void ReadLoop();
  std::size_t ReadAllowance() const;
  void MarkUnexpectedThreadFailure() noexcept;
  void AppendChunk(const char* data, DWORD size);
  void MarkReadFinished(DWORD error);
  void NotifyAvailable(WakeCallback callback);

  nexus_web_helper::ScopedKernelHandle pipe_handle_;
  nexus_web_helper::ScopedKernelHandle reader_stopped_event_;
  nexus_web_helper::ScopedKernelHandle reader_thread_;
  WakeCallback wake_callback_;
  mutable std::mutex mutex_;
  std::condition_variable capacity_available_;
  std::size_t processing_bytes_ = 0, processing_lines_ = 0;
  nexus_web_helper::ControlLineBuffer buffer_;
  bool pipe_closed_ = false;
  bool read_failed_ = false;
  DWORD read_error_ = ERROR_SUCCESS;
  std::atomic<bool> stop_requested_{false};
  unsigned reader_thread_id_ = 0;
  bool started_ = false;
};

#endif  // NEXUS_WEB_UI_RUNTIME_CONTROL_PIPE_READER_H_
