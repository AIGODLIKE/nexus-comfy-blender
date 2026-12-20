#if defined(_WIN32)
#define NEXUS_WEB_BRIDGE_API __declspec(dllexport)
#endif

#include "../../include/nexus_web_bridge.h"
#include "../../include/nexus_web_page_fault.h"
#include <string.h>

/* Reading pins one record but never consumes it. Only its matching ack can. */
static int copy_fault(NexusWebPageFault* slot, void* output) {
  if (!nexus_page_fault_claim(slot, NEXUS_PAGE_FAULT_READING)) return 0;
  memcpy(output, slot, NEXUS_PAGE_FAULT_SIZE);
  nexus_page_fault_publish(slot, NEXUS_PAGE_FAULT_READY);
  return 1;
}

NEXUS_WEB_BRIDGE_API int nexus_web_bridge_upstream_copy_fault(
    void* slot, void* output, uint32_t capacity) {
  if (!slot || !output || capacity < NEXUS_PAGE_FAULT_SIZE) return -1;
  return copy_fault((NexusWebPageFault*)slot, output);
}

NEXUS_WEB_BRIDGE_API int nexus_web_bridge_upstream_copy_faults(
    void* table, void* output, uint32_t capacity) {
  const uintptr_t size = NEXUS_PAGE_FAULT_COUNT * NEXUS_PAGE_FAULT_SIZE;
  const uintptr_t source = (uintptr_t)table;
  const uintptr_t destination = (uintptr_t)output;
  if (!table || !output || capacity < size || source % sizeof(uint64_t)) return -1;
  if ((source <= destination ? destination - source : source - destination) < size) return -1;
  NexusWebPageFault* slots = (NexusWebPageFault*)table;
  unsigned char* bytes = (unsigned char*)output;
  int count = 0;
  for (int index = 0; index < NEXUS_PAGE_FAULT_COUNT; ++index) {
    count += copy_fault(slots + index, bytes + count * NEXUS_PAGE_FAULT_SIZE);
  }
  return count;
}
