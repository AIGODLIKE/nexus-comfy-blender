#ifndef NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_RESOURCE_SCHEME_FS_H_
#define NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_RESOURCE_SCHEME_FS_H_

#include <cstddef>
#include <cstdint>
#include <memory>
#include <string>

#include "common/runtime/local_page_handler.h"
#include "common/runtime/resource_store.h"
#include "runtime/scoped_posix_resource.h"

namespace nexus_web_resource_scheme {

std::string JoinPath(const std::string& left, const std::string& right);

using ScopedFileDescriptor = nexus_web_helper::ScopedFileDescriptor;

ScopedFileDescriptor OpenExistingFileWithinRoot(const std::string& root,
                                                const std::string& path);
bool PathExists(const std::string& path);
ScopedFileDescriptor OpenNewFileWithinRoot(const std::string& root,
                                           const std::string& path);
bool WriteAll(int fd, const std::string& data);
bool FlushFile(int fd);
bool ReadFileChunk(int fd,
                   void* data,
                   std::size_t max_bytes,
                   ssize_t* bytes_read);
bool RenameNewFileWithinRoot(const std::string& root,
                             const std::string& source,
                             const std::string& destination);
bool UnlinkFileWithinRoot(const std::string& root, const std::string& path);
bool FileSizeMatches(int fd, std::int64_t expected);
bool ReadFileToStringLimited(int fd, std::size_t max_bytes, std::string* text);

std::shared_ptr<const ResourceStore> CreateResourceStore(std::string root);

// Returns a root-confined opener for serving virtual-localhost pages. The
// returned opener independently re-validates the final filesystem identity on
// every call.
RootConfinedFileOpener CreateRootConfinedFileOpener();

}  // namespace nexus_web_resource_scheme

#endif  // NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_RESOURCE_SCHEME_FS_H_
