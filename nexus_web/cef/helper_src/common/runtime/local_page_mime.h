#ifndef NEXUS_WEB_HELPER_COMMON_RUNTIME_LOCAL_PAGE_MIME_H_
#define NEXUS_WEB_HELPER_COMMON_RUNTIME_LOCAL_PAGE_MIME_H_

#include <map>
#include <memory>
#include <set>
#include <string>

namespace nexus_web_resource_scheme {

struct LocalPageMimeRules {
  std::string fallback;
  std::string extensionless_main;
  std::map<std::string, std::string> mappings;
  std::set<std::string> utf8;
};

std::shared_ptr<const LocalPageMimeRules> ParseLocalPageMimeRules(
    const std::string& content);
std::string MimeForPath(const LocalPageMimeRules& rules,
                        const std::string& path, bool main_document = false);
bool MimeUsesUtf8Charset(const LocalPageMimeRules& rules, const std::string& mime);

// Factories may predate preparation. Publish once; each handler retains its
// own immutable snapshot across sequential callbacks on different threads.
class LocalPageMimeSnapshot {
 public:
  bool Publish(std::shared_ptr<const LocalPageMimeRules> rules);
  std::shared_ptr<const LocalPageMimeRules> Read() const;

 private:
  std::shared_ptr<const LocalPageMimeRules> rules_;
};

}  // namespace nexus_web_resource_scheme

#endif  // NEXUS_WEB_HELPER_COMMON_RUNTIME_LOCAL_PAGE_MIME_H_
