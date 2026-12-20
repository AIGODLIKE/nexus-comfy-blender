#ifndef NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_STORE_H_
#define NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_STORE_H_

#include <cstddef>
#include <cstdint>
#include <memory>
#include <string>

namespace nexus_web_resource_scheme {

class ResourceFile {
 public:
  ResourceFile() = default;
  ResourceFile(const ResourceFile&) = delete;
  ResourceFile& operator=(const ResourceFile&) = delete;
  virtual ~ResourceFile() = default;

  virtual bool IsValid() const = 0;
  virtual bool Read(void* data,
                    std::size_t max_bytes,
                    std::size_t* bytes_read) = 0;
  virtual bool ReadToStringLimited(std::size_t max_bytes,
                                   std::string* text) = 0;
  virtual bool WriteAll(const std::string& data) = 0;
  virtual bool Flush() = 0;
  virtual bool SizeMatches(std::int64_t expected) const = 0;
  // Returns the file size in bytes. Default implementation reports "not
  // supported"; platforms that can stat their files override it.
  virtual bool GetSize(std::int64_t* size) const { return false; }
  // Moves the read position to |offset| for sequential reads. Default
  // implementation reports "not supported"; local-page Range serving overrides
  // it on platforms that can seek.
  virtual bool SeekTo(std::int64_t offset) { return false; }
};

class ResourceStoreFileSystem {
 public:
  ResourceStoreFileSystem() = default;
  ResourceStoreFileSystem(const ResourceStoreFileSystem&) = delete;
  ResourceStoreFileSystem& operator=(const ResourceStoreFileSystem&) = delete;
  virtual ~ResourceStoreFileSystem() = default;

  virtual bool IsConfigured() const = 0;
  virtual std::unique_ptr<ResourceFile> OpenExisting(
      const std::string& directory,
      const std::string& file_name) const = 0;
  virtual std::unique_ptr<ResourceFile> CreateNew(
      const std::string& directory,
      const std::string& file_name) const = 0;
  virtual bool Exists(const std::string& directory,
                      const std::string& file_name) const = 0;
  virtual bool CommitNew(const std::string& source_directory,
                         const std::string& source_file_name,
                         const std::string& destination_directory,
                         const std::string& destination_file_name) const = 0;
  virtual bool Delete(const std::string& directory,
                      const std::string& file_name) const = 0;
};

class ResourceStore {
 public:
  ResourceStore() = default;
  ResourceStore(const ResourceStore&) = delete;
  ResourceStore& operator=(const ResourceStore&) = delete;
  virtual ~ResourceStore() = default;

  virtual bool IsConfigured() const = 0;
  virtual std::unique_ptr<ResourceFile> OpenManifest(
      const std::string& digest) const = 0;
  virtual std::unique_ptr<ResourceFile> OpenData(
      const std::string& data_file_name) const = 0;
  virtual std::unique_ptr<ResourceFile> CreateTemp(
      const std::string& data_file_name,
      const std::string& token_short_digest) const = 0;
  virtual bool DataExists(const std::string& data_file_name) const = 0;
  virtual bool CommitTemp(const std::string& data_file_name,
                          const std::string& token_short_digest) const = 0;
  virtual bool DeleteTemp(const std::string& data_file_name,
                          const std::string& token_short_digest) const = 0;
  virtual bool DeleteData(const std::string& data_file_name) const = 0;
  virtual bool DeleteManifest(const std::string& digest) const = 0;
};

std::shared_ptr<const ResourceStore> CreateResourceStore(
    std::unique_ptr<ResourceStoreFileSystem> file_system);

}  // namespace nexus_web_resource_scheme

#endif  // NEXUS_WEB_HELPER_COMMON_RUNTIME_RESOURCE_STORE_H_
