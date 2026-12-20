#ifndef NEXUS_WEB_UI_RUNTIME_RUNTIME_RESOURCE_SCHEME_FS_H_
#define NEXUS_WEB_UI_RUNTIME_RUNTIME_RESOURCE_SCHEME_FS_H_

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <cstddef>
#include <cstdint>
#include <memory>
#include <string>

#include "common/runtime/local_page_handler.h"
#include "common/runtime/resource_store.h"
#include "win/scoped_resources.h"

namespace nexus_web_resource_scheme {

std::wstring AsciiToWide(const std::string& value);
std::wstring JoinPath(const std::wstring& left, const std::wstring& right);
std::wstring JoinPath(const std::wstring& left, const std::string& right);

using ScopedFileHandle = nexus_web_helper::ScopedFileHandle;

ScopedFileHandle OpenExistingFileWithinRoot(const std::wstring& root,
                                            const std::wstring& path);
bool PathExists(const std::wstring& path);
ScopedFileHandle OpenNewFileWithinRoot(const std::wstring& root,
                                       const std::wstring& path);
bool WriteAll(HANDLE file, const std::string& data);
bool FlushFile(HANDLE file);
bool RenameNewFileWithinRoot(const std::wstring& root,
                             const std::wstring& source,
                             const std::wstring& destination);
bool UnlinkFileWithinRoot(const std::wstring& root, const std::wstring& path);
bool FileSizeMatches(HANDLE file, std::int64_t expected);
bool ReadFileToStringLimited(HANDLE file,
                             std::size_t max_bytes,
                             std::string* text);

std::shared_ptr<const ResourceStore> CreateResourceStore(std::wstring root);

// Returns a root-confined opener for serving virtual-localhost pages. The
// returned opener independently re-validates the final filesystem identity on
// every call.
RootConfinedFileOpener CreateRootConfinedFileOpener();

}  // namespace nexus_web_resource_scheme

#endif  // NEXUS_WEB_UI_RUNTIME_RUNTIME_RESOURCE_SCHEME_FS_H_
