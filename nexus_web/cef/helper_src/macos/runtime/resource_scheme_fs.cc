#include "runtime/resource_scheme_fs.h"

#include <fcntl.h>
#include <limits.h>
#include <sys/stat.h>
#include <unistd.h>

#include <cerrno>
#include <cstdio>
#include <memory>
#include <string>
#include <utility>

namespace nexus_web_resource_scheme {
namespace {

bool StartsWithPath(const std::string& path, const std::string& root) {
  return path == root ||
         (path.size() > root.size() && path.compare(0, root.size(), root) == 0 &&
          path[root.size()] == '/');
}

bool CanonicalPath(const std::string& path, std::string* canonical) {
  char buffer[PATH_MAX];
  if (::realpath(path.c_str(), buffer) == nullptr) {
    return false;
  }
  *canonical = buffer;
  return true;
}

bool RootDirectoryIsSafe(const std::string& root) {
  struct stat info;
  return ::lstat(root.c_str(), &info) == 0 && S_ISDIR(info.st_mode) &&
         !S_ISLNK(info.st_mode);
}

bool FileDescriptorPathWithinRoot(int fd, const std::string& root) {
  char path[PATH_MAX];
  if (::fcntl(fd, F_GETPATH, path) != 0) {
    return false;
  }
  std::string root_real;
  std::string path_real;
  if (!CanonicalPath(root, &root_real) || !CanonicalPath(path, &path_real)) {
    return false;
  }
  return StartsWithPath(path_real, root_real);
}

}  // namespace

std::string JoinPath(const std::string& left, const std::string& right) {
  if (left.empty()) {
    return right;
  }
  if (left.back() == '/') {
    return left + right;
  }
  return left + "/" + right;
}

ScopedFileDescriptor OpenExistingFileWithinRoot(const std::string& root,
                                                const std::string& path) {
  if (!RootDirectoryIsSafe(root)) {
    return ScopedFileDescriptor();
  }
  std::string root_real;
  std::string path_real;
  if (!CanonicalPath(root, &root_real) || !CanonicalPath(path, &path_real) ||
      !StartsWithPath(path_real, root_real)) {
    return ScopedFileDescriptor();
  }
  struct stat link_info;
  if (::lstat(path.c_str(), &link_info) != 0 || S_ISLNK(link_info.st_mode)) {
    return ScopedFileDescriptor();
  }
  ScopedFileDescriptor file(
      ::open(path_real.c_str(), O_RDONLY | O_CLOEXEC | O_NOFOLLOW));
  if (!file.IsValid()) {
    return ScopedFileDescriptor();
  }
  struct stat info;
  if (::fstat(file.get(), &info) != 0 || !S_ISREG(info.st_mode) ||
      !FileDescriptorPathWithinRoot(file.get(), root)) {
    return ScopedFileDescriptor();
  }
  return file;
}

bool PathExists(const std::string& path) {
  struct stat info;
  return ::lstat(path.c_str(), &info) == 0;
}

ScopedFileDescriptor OpenNewFileWithinRoot(const std::string& root,
                                           const std::string& path) {
  if (!RootDirectoryIsSafe(root)) {
    return ScopedFileDescriptor();
  }
  std::string root_real;
  std::string parent_real;
  const std::size_t separator = path.find_last_of('/');
  if (separator == std::string::npos) {
    return ScopedFileDescriptor();
  }
  const std::string parent = path.substr(0, separator);
  if (!CanonicalPath(root, &root_real) || !CanonicalPath(parent, &parent_real) ||
      !StartsWithPath(parent_real, root_real) || PathExists(path)) {
    return ScopedFileDescriptor();
  }
  ScopedFileDescriptor file(::open(path.c_str(), O_WRONLY | O_CREAT | O_EXCL |
                                                 O_CLOEXEC | O_NOFOLLOW,
                                   0600));
  if (!file.IsValid()) {
    return ScopedFileDescriptor();
  }
  struct stat info;
  if (::fstat(file.get(), &info) != 0 || !S_ISREG(info.st_mode) ||
      !FileDescriptorPathWithinRoot(file.get(), root)) {
    return ScopedFileDescriptor();
  }
  return file;
}

bool WriteAll(int fd, const std::string& data) {
  std::size_t offset = 0;
  while (offset < data.size()) {
    const ssize_t written =
        ::write(fd, data.data() + offset, data.size() - offset);
    if (written < 0 && errno == EINTR) {
      continue;
    }
    if (written <= 0) {
      return false;
    }
    offset += static_cast<std::size_t>(written);
  }
  return true;
}

bool FlushFile(int fd) {
  if (fd < 0) {
    return false;
  }
  while (::fsync(fd) != 0) {
    if (errno != EINTR) {
      return false;
    }
  }
  return true;
}

bool ReadFileChunk(int fd,
                   void* data,
                   std::size_t max_bytes,
                   ssize_t* bytes_read) {
  if (fd < 0 || data == nullptr || bytes_read == nullptr) {
    return false;
  }
  while (true) {
    const ssize_t result = ::read(fd, data, max_bytes);
    if (result < 0 && errno == EINTR) {
      continue;
    }
    if (result < 0) {
      return false;
    }
    *bytes_read = result;
    return true;
  }
}

bool RenameNewFileWithinRoot(const std::string& root,
                             const std::string& source,
                             const std::string& destination) {
  if (!RootDirectoryIsSafe(root) || PathExists(destination)) {
    return false;
  }
  std::string root_real;
  std::string source_real;
  const std::size_t separator = destination.find_last_of('/');
  if (separator == std::string::npos) {
    return false;
  }
  std::string destination_parent_real;
  struct stat source_info;
  if (::lstat(source.c_str(), &source_info) != 0 ||
      S_ISLNK(source_info.st_mode) || !S_ISREG(source_info.st_mode) ||
      !CanonicalPath(root, &root_real) || !CanonicalPath(source, &source_real) ||
      !StartsWithPath(source_real, root_real) ||
      !CanonicalPath(destination.substr(0, separator),
                     &destination_parent_real) ||
      !StartsWithPath(destination_parent_real, root_real)) {
    return false;
  }
  if (::renameatx_np(AT_FDCWD, source.c_str(), AT_FDCWD,
                     destination.c_str(), RENAME_EXCL) == 0) {
    return true;
  }
  if (::link(source.c_str(), destination.c_str()) != 0) {
    return false;
  }
  ::unlink(source.c_str());
  return true;
}

bool UnlinkFileWithinRoot(const std::string& root, const std::string& path) {
  ScopedFileDescriptor file = OpenExistingFileWithinRoot(root, path);
  if (!file.IsValid()) {
    return false;
  }
  file.Close();
  return ::unlink(path.c_str()) == 0;
}

bool FileSizeMatches(int fd, std::int64_t expected) {
  struct stat info;
  if (fd < 0 || ::fstat(fd, &info) != 0 || !S_ISREG(info.st_mode)) {
    return false;
  }
  return static_cast<std::int64_t>(info.st_size) == expected;
}

bool ReadFileToStringLimited(int fd,
                             std::size_t max_bytes,
                             std::string* text) {
  if (fd < 0 || text == nullptr) {
    return false;
  }
  if (::lseek(fd, 0, SEEK_SET) < 0) {
    return false;
  }
  text->clear();
  char buffer[16 * 1024];
  while (true) {
    ssize_t bytes_read = 0;
    if (!ReadFileChunk(fd, buffer, sizeof(buffer), &bytes_read)) {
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

class PosixResourceFile final : public ResourceFile {
 public:
  explicit PosixResourceFile(ScopedFileDescriptor file)
      : file_(std::move(file)) {}

  bool IsValid() const override { return file_.IsValid(); }

  bool Read(void* data,
            std::size_t max_bytes,
            std::size_t* bytes_read) override {
    ssize_t result = 0;
    if (bytes_read == nullptr ||
        !ReadFileChunk(file_.get(), data, max_bytes, &result)) {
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
    if (size == nullptr) {
      return false;
    }
    struct stat info;
    if (file_.get() < 0 || ::fstat(file_.get(), &info) != 0 ||
        !S_ISREG(info.st_mode)) {
      return false;
    }
    *size = static_cast<std::int64_t>(info.st_size);
    return true;
  }

  bool SeekTo(std::int64_t offset) override {
    if (file_.get() < 0 || offset < 0 ||
        ::lseek(file_.get(), static_cast<off_t>(offset), SEEK_SET) < 0) {
      return false;
    }
    return true;
  }

 private:
  ScopedFileDescriptor file_;
};

class PosixResourceFileSystem final : public ResourceStoreFileSystem {
 public:
  explicit PosixResourceFileSystem(std::string root) : root_(std::move(root)) {}

  bool IsConfigured() const override { return !root_.empty(); }

  std::unique_ptr<ResourceFile> OpenExisting(
      const std::string& directory,
      const std::string& file_name) const override {
    return std::make_unique<PosixResourceFile>(OpenExistingFileWithinRoot(
        root_, Path(directory, file_name)));
  }

  std::unique_ptr<ResourceFile> CreateNew(
      const std::string& directory,
      const std::string& file_name) const override {
    return std::make_unique<PosixResourceFile>(OpenNewFileWithinRoot(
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
  std::string Path(const std::string& directory,
                   const std::string& file_name) const {
    return JoinPath(JoinPath(root_, directory), file_name);
  }

  const std::string root_;
};

}  // namespace

std::shared_ptr<const ResourceStore> CreateResourceStore(std::string root) {
  return CreateResourceStore(
      std::make_unique<PosixResourceFileSystem>(std::move(root)));
}

RootConfinedFileOpener CreateRootConfinedFileOpener() {
  return [](const std::string& root_path,
            const std::string& relative_path)
             -> std::unique_ptr<ResourceFile> {
    ScopedFileDescriptor file = OpenExistingFileWithinRoot(
        root_path, JoinPath(root_path, relative_path));
    if (!file.IsValid()) {
      return nullptr;
    }
    return std::make_unique<PosixResourceFile>(std::move(file));
  };
}

}  // namespace nexus_web_resource_scheme
