#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include "runtime/resource_scheme_fs.h"

#include <algorithm>
#include <cstddef>
#include <memory>
#include <string>
#include <utility>

#include "win/path.h"
#include "win/security.h"
#include "win/utf8.h"

namespace nexus_web_resource_scheme {
namespace {

constexpr wchar_t kPathSeparator = L'\\';

bool RootDirectoryIsSafe(const std::wstring& root) {
  const DWORD attributes = GetFileAttributesW(root.c_str());
  return attributes != INVALID_FILE_ATTRIBUTES &&
         (attributes & FILE_ATTRIBUTE_DIRECTORY) != 0 &&
         (attributes & FILE_ATTRIBUTE_REPARSE_POINT) == 0;
}

}  // namespace

std::wstring AsciiToWide(const std::string& value) {
  std::wstring result;
  result.reserve(value.size());
  for (char ch : value) {
    result.push_back(static_cast<unsigned char>(ch));
  }
  return result;
}

std::wstring JoinPath(const std::wstring& left, const std::wstring& right) {
  if (left.empty()) {
    return right;
  }
  if (left.back() == L'\\' || left.back() == L'/') {
    return left + right;
  }
  return left + kPathSeparator + right;
}

std::wstring JoinPath(const std::wstring& left, const std::string& right) {
  return JoinPath(left, AsciiToWide(right));
}

ScopedFileHandle OpenExistingFileWithinRoot(const std::wstring& root,
                                            const std::wstring& path) {
  if (!RootDirectoryIsSafe(root) || !PathIsSafeWithinRoot(root, path)) {
    return ScopedFileHandle();
  }
  HANDLE handle = CreateFileW(
      path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE, nullptr,
      OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT,
      nullptr);
  ScopedFileHandle file(handle);
  if (!file.IsValid()) {
    return ScopedFileHandle();
  }
  BY_HANDLE_FILE_INFORMATION info = {};
  if (!GetFileInformationByHandle(file.get(), &info) ||
      (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0 ||
      (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0 ||
      !HandleFinalPathIsWithinRoot(file.get(), root)) {
    return ScopedFileHandle();
  }
  return file;
}

bool PathExists(const std::wstring& path) {
  return GetFileAttributesW(path.c_str()) != INVALID_FILE_ATTRIBUTES;
}

ScopedFileHandle OpenNewFileWithinRoot(const std::wstring& root,
                                       const std::wstring& path) {
  const std::size_t separator = path.find_last_of(L"\\/");
  if (separator == std::wstring::npos) {
    return ScopedFileHandle();
  }
  const std::wstring parent = path.substr(0, separator);
  if (!RootDirectoryIsSafe(root) || !PathIsSafeWithinRoot(root, parent) ||
      PathExists(path)) {
    return ScopedFileHandle();
  }
  HANDLE handle = CreateFileW(path.c_str(), GENERIC_WRITE, 0, nullptr,
                              CREATE_NEW,
                              FILE_ATTRIBUTE_NORMAL |
                                  FILE_FLAG_OPEN_REPARSE_POINT,
                              nullptr);
  ScopedFileHandle file(handle);
  if (!file.IsValid()) {
    return ScopedFileHandle();
  }
  BY_HANDLE_FILE_INFORMATION info = {};
  if (!GetFileInformationByHandle(file.get(), &info) ||
      (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0 ||
      (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0 ||
      !HandleFinalPathIsWithinRoot(file.get(), root)) {
    return ScopedFileHandle();
  }
  return file;
}

bool WriteAll(HANDLE file, const std::string& data) {
  std::size_t offset = 0;
  while (offset < data.size()) {
    const std::size_t remaining = data.size() - offset;
    const DWORD chunk = static_cast<DWORD>(
        std::min<std::size_t>(remaining, 1024 * 1024));
    DWORD written = 0;
    if (!WriteFile(file, data.data() + offset, chunk, &written, nullptr) ||
        written == 0) {
      return false;
    }
    offset += written;
  }
  return true;
}

bool FlushFile(HANDLE file) {
  return file != INVALID_HANDLE_VALUE && file != nullptr &&
         FlushFileBuffers(file) != 0;
}

bool RenameNewFileWithinRoot(const std::wstring& root,
                             const std::wstring& source,
                             const std::wstring& destination) {
  const std::size_t separator = destination.find_last_of(L"\\/");
  if (separator == std::wstring::npos || !RootDirectoryIsSafe(root) ||
      PathExists(destination) || !PathIsSafeWithinRoot(root, source) ||
      !PathIsSafeWithinRoot(root, destination.substr(0, separator))) {
    return false;
  }
  return MoveFileExW(source.c_str(), destination.c_str(),
                     MOVEFILE_WRITE_THROUGH) != 0;
}

bool UnlinkFileWithinRoot(const std::wstring& root, const std::wstring& path) {
  if (!RootDirectoryIsSafe(root) || !PathIsSafeWithinRoot(root, path)) {
    return false;
  }
  HANDLE handle = CreateFileW(
      path.c_str(), DELETE, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
      nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT,
      nullptr);
  ScopedFileHandle file(handle);
  if (!file.IsValid()) {
    return false;
  }
  BY_HANDLE_FILE_INFORMATION info = {};
  if (!GetFileInformationByHandle(file.get(), &info) ||
      (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0 ||
      (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0 ||
      !HandleFinalPathIsWithinRoot(file.get(), root)) {
    return false;
  }
  FILE_DISPOSITION_INFO disposition = {};
  disposition.DeleteFile = TRUE;
  return SetFileInformationByHandle(file.get(), FileDispositionInfo,
                                    &disposition,
                                    sizeof(disposition)) != 0;
}

bool FileSizeMatches(HANDLE file, std::int64_t expected) {
  LARGE_INTEGER size = {};
  if (file == INVALID_HANDLE_VALUE || file == nullptr ||
      !GetFileSizeEx(file, &size)) {
    return false;
  }
  return size.QuadPart == expected;
}

bool ReadFileToStringLimited(HANDLE file,
                             std::size_t max_bytes,
                             std::string* text) {
  if (file == INVALID_HANDLE_VALUE || file == nullptr || text == nullptr) {
    return false;
  }
  LARGE_INTEGER zero = {};
  if (!SetFilePointerEx(file, zero, nullptr, FILE_BEGIN)) {
    return false;
  }
  text->clear();
  char buffer[16 * 1024];
  while (true) {
    DWORD bytes_read = 0;
    if (!ReadFile(file, buffer, static_cast<DWORD>(sizeof(buffer)),
                  &bytes_read, nullptr)) {
      return false;
    }
    if (bytes_read == 0) {
      return true;
    }
    const std::size_t bytes = static_cast<std::size_t>(bytes_read);
    if (bytes > max_bytes || text->size() > max_bytes - bytes) {
      return false;
    }
    text->append(buffer, bytes);
  }
}

namespace {

class WindowsResourceFile final : public ResourceFile {
 public:
  explicit WindowsResourceFile(ScopedFileHandle file)
      : file_(std::move(file)) {}

  bool IsValid() const override { return file_.IsValid(); }

  bool Read(void* data,
            std::size_t max_bytes,
            std::size_t* bytes_read) override {
    if (!file_.IsValid() || data == nullptr || bytes_read == nullptr ||
        max_bytes > static_cast<std::size_t>(MAXDWORD)) {
      return false;
    }
    DWORD result = 0;
    if (!ReadFile(file_.get(), data, static_cast<DWORD>(max_bytes), &result,
                  nullptr)) {
      return false;
    }
    *bytes_read = static_cast<std::size_t>(result);
    return true;
  }

  bool ReadToStringLimited(std::size_t max_bytes,
                           std::string* text) override {
    return ReadFileToStringLimited(file_.get(), max_bytes, text);
  }

  bool WriteAll(const std::string& data) override {
    return nexus_web_resource_scheme::WriteAll(file_.get(), data);
  }

  bool Flush() override { return FlushFile(file_.get()); }

  bool SizeMatches(std::int64_t expected) const override {
    return FileSizeMatches(file_.get(), expected);
  }

  bool GetSize(std::int64_t* size) const override {
    if (size == nullptr || !file_.IsValid()) {
      return false;
    }
    LARGE_INTEGER value = {};
    if (!GetFileSizeEx(file_.get(), &value)) {
      return false;
    }
    *size = value.QuadPart;
    return true;
  }

  bool SeekTo(std::int64_t offset) override {
    if (!file_.IsValid() || offset < 0) {
      return false;
    }
    LARGE_INTEGER position = {};
    position.QuadPart = offset;
    return SetFilePointerEx(file_.get(), position, nullptr, FILE_BEGIN) != 0;
  }

 private:
  ScopedFileHandle file_;
};

class WindowsResourceFileSystem final : public ResourceStoreFileSystem {
 public:
  explicit WindowsResourceFileSystem(std::wstring root)
      : root_(std::move(root)) {}

  bool IsConfigured() const override { return !root_.empty(); }

  std::unique_ptr<ResourceFile> OpenExisting(
      const std::string& directory,
      const std::string& file_name) const override {
    return std::make_unique<WindowsResourceFile>(OpenExistingFileWithinRoot(
        root_, Path(directory, file_name)));
  }

  std::unique_ptr<ResourceFile> CreateNew(
      const std::string& directory,
      const std::string& file_name) const override {
    return std::make_unique<WindowsResourceFile>(OpenNewFileWithinRoot(
        root_, Path(directory, file_name)));
  }

  bool Exists(const std::string& directory,
              const std::string& file_name) const override {
    return RootDirectoryIsSafe(root_) &&
           PathExists(Path(directory, file_name));
  }

  bool CommitNew(const std::string& source_directory,
                 const std::string& source_file_name,
                 const std::string& destination_directory,
                 const std::string& destination_file_name) const override {
    return RenameNewFileWithinRoot(
        root_, Path(source_directory, source_file_name),
        Path(destination_directory, destination_file_name));
  }

  bool Delete(const std::string& directory,
              const std::string& file_name) const override {
    return UnlinkFileWithinRoot(root_, Path(directory, file_name));
  }

 private:
  std::wstring Path(const std::string& directory,
                    const std::string& file_name) const {
    return JoinPath(JoinPath(root_, directory), file_name);
  }

  const std::wstring root_;
};

}  // namespace

std::shared_ptr<const ResourceStore> CreateResourceStore(std::wstring root) {
  return CreateResourceStore(
      std::make_unique<WindowsResourceFileSystem>(std::move(root)));
}

RootConfinedFileOpener CreateRootConfinedFileOpener() {
  return [](const std::string& root_path,
            const std::string& relative_path)
             -> std::unique_ptr<ResourceFile> {
    const std::wstring root = WideFromUtf8(root_path);
    const std::wstring relative = WideFromUtf8(relative_path);
    if ((!root_path.empty() && root.empty()) ||
        (!relative_path.empty() && relative.empty())) {
      return nullptr;
    }
    const std::wstring path = JoinPath(root, relative);
    ScopedFileHandle file = OpenExistingFileWithinRoot(root, path);
    if (!file.IsValid()) {
      return nullptr;
    }
    return std::make_unique<WindowsResourceFile>(std::move(file));
  };
}

}  // namespace nexus_web_resource_scheme
