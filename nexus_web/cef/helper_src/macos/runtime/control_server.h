#ifndef CEF_TESTS_NEXUS_CEF_PROBE_RUNTIME_CONTROL_SERVER_H_
#define CEF_TESTS_NEXUS_CEF_PROBE_RUNTIME_CONTROL_SERVER_H_

#include <string>
#include <vector>

#include "runtime/scoped_posix_resource.h"
#include "common/contract/control_buffer.h"

class ControlServer {
 public:
  struct PollResult {
    std::vector<std::string> lines;
    bool needs_reopen = false;
    bool failed = false;
  };

  explicit ControlServer(std::string fifo_path);
  ~ControlServer();

  bool EnsureOpen();
  bool WaitForInput(int timeout_ms) const;
  void Close();
  PollResult PollLines();

 private:
  std::string fifo_path_;
  nexus_web_helper::ScopedFileDescriptor fd_;
  nexus_web_helper::ControlLineBuffer buffer_;
};

#endif  // CEF_TESTS_NEXUS_CEF_PROBE_RUNTIME_CONTROL_SERVER_H_
