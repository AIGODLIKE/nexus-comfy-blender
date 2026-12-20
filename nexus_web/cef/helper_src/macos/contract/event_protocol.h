#ifndef CEF_TESTS_NEXUS_CEF_PROBE_CONTRACT_EVENT_PROTOCOL_H_
#define CEF_TESTS_NEXUS_CEF_PROBE_CONTRACT_EVENT_PROTOCOL_H_

#include <cstddef>
#include <initializer_list>
#include <string>
#include <utility>

#include "common/contract/event_payload.h"

double SteadyNowMs();
double WallNowMs();
std::string SanitizedUrl(const std::string& url);
std::string SourceKindForSurfaceUrl(const std::string& url);
std::string ObjectDetail(
    std::initializer_list<std::pair<std::string, std::string>> values);
#endif  // CEF_TESTS_NEXUS_CEF_PROBE_CONTRACT_EVENT_PROTOCOL_H_
