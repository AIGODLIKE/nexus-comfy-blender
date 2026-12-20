#ifndef NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_READ_STREAM_H_
#define NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_READ_STREAM_H_

#include <cstdint>
#include <memory>
#include <mutex>
#include <string>

#include "common/runtime/resource_store.h"

namespace nexus_web_resource_scheme {

// CEF may cancel on the IO thread while a worker is reading. The stream owns
// the handle and reservation together, and settles them before releasing the
// last chunk instead of relying on another Read or destruction callback.
class ResourceReadStream {
 public:
  ~ResourceReadStream();
  bool Open(std::unique_ptr<ResourceFile> file, std::int64_t length,
            std::string* reason);
  bool Read(void* destination, int requested, int* delivered);
  void Cancel();

 private:
  void CloseLocked();
  std::mutex mutex_;
  std::unique_ptr<ResourceFile> file_;
  std::int64_t length_ = 0;
  std::int64_t delivered_ = 0;
  bool reserved_ = false;
};

}  // namespace nexus_web_resource_scheme
#endif
