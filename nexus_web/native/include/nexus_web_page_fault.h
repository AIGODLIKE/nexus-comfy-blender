#ifndef NEXUS_WEB_PAGE_FAULT_H_
#define NEXUS_WEB_PAGE_FAULT_H_

#include <stdint.h>
#if defined(_WIN32)
#include <windows.h>
#include <intrin.h>
#endif

enum {
  NEXUS_PAGE_FAULT_COUNT = 64,
  NEXUS_PAGE_FAULT_SIZE = 512,
  NEXUS_PAGE_FAULT_FREE = 0,
  NEXUS_PAGE_FAULT_RESERVED = 1,
  NEXUS_PAGE_FAULT_READY = 2,
  NEXUS_PAGE_FAULT_READING = 3,
  NEXUS_PAGE_FAULT_WRITING = 4
};

typedef struct NexusWebPageFault {
  uint8_t state;
  uint8_t reserved0[7];
  uint64_t epoch;
  uint64_t sequence;
  uint32_t surface_length;
  uint32_t document_length;
  uint32_t reason_length;
  uint8_t reserved1[4];
  char surface[64];
  char document[128];
  char reason[256];
  uint64_t surface_sequence;
  uint64_t page_generation;
  uint8_t reserved2[8];
} NexusWebPageFault;

static inline uint8_t nexus_page_fault_state(const NexusWebPageFault* slot) {
#if defined(_WIN32)
  uint8_t state = *(volatile const uint8_t*)&slot->state;
  MemoryBarrier();
  return state;
#else
  return __atomic_load_n(&slot->state, __ATOMIC_ACQUIRE);
#endif
}

static inline void nexus_page_fault_publish(NexusWebPageFault* slot, uint8_t state) {
#if defined(_WIN32)
  MemoryBarrier();
  *(volatile uint8_t*)&slot->state = state;
#else
  __atomic_store_n(&slot->state, state, __ATOMIC_RELEASE);
#endif
}

static inline int nexus_page_fault_claim(NexusWebPageFault* slot, uint8_t state) {
#if defined(_WIN32)
  return (uint8_t)_InterlockedCompareExchange8((volatile char*)&slot->state,
                                            (char)state, NEXUS_PAGE_FAULT_READY) == NEXUS_PAGE_FAULT_READY;
#else
  uint8_t expected = NEXUS_PAGE_FAULT_READY;
  return __atomic_compare_exchange_n(&slot->state, &expected, state, 0,
                                      __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
#endif
}

#endif
