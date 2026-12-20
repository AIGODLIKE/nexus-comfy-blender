#ifndef NEXUS_WEB_HELPER_PAGE_FAULTS_H_
#define NEXUS_WEB_HELPER_PAGE_FAULTS_H_

#include <cstddef>
#include <cstdint>
#include <string>

#include "../../../../native/include/nexus_web_page_fault.h"

// The helper UI thread is the sole producer and ACK consumer. The host only
// pins READY records while copying; page teardown never clears terminal records.
class PageFaultStore {
 public:
  void Initialize(void* data, std::uint64_t epoch);
  bool Reserve(const std::string& surface, const std::string& document,
               std::uint64_t surface_sequence, std::uint64_t page_generation);
  bool Bind(const std::string& surface, const std::string& pending,
            const std::string& document);
  bool Terminate(const std::string& surface, const std::string& document,
                 const std::string& reason);
  void Release(const std::string& surface, const std::string& document);
  bool Acknowledge(std::uint64_t epoch, const std::string& surface,
                   const std::string& document, std::uint64_t sequence);

 private:
  NexusWebPageFault* slots_ = nullptr;
  std::uint64_t epoch_ = 0;
  std::uint64_t next_sequence_ = 1;
};

#endif
