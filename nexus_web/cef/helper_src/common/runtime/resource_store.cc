#include "common/runtime/resource_store.h"

#include <utility>

namespace nexus_web_resource_scheme {
namespace {

constexpr char kManifestDirectory[] = "manifests";
constexpr char kDataDirectory[] = "data";
constexpr char kTempDirectory[] = "tmp";
constexpr char kManifestSuffix[] = ".json";

std::string TempFileName(const std::string& data_file_name,
                         const std::string& token_short_digest) {
  return data_file_name + "." + token_short_digest + ".tmp";
}

class CommonResourceStore final : public ResourceStore {
 public:
  explicit CommonResourceStore(
      std::unique_ptr<ResourceStoreFileSystem> file_system)
      : file_system_(std::move(file_system)) {}

  bool IsConfigured() const override {
    return file_system_ && file_system_->IsConfigured();
  }

  std::unique_ptr<ResourceFile> OpenManifest(
      const std::string& digest) const override {
    return OpenExisting(kManifestDirectory, digest + kManifestSuffix);
  }

  std::unique_ptr<ResourceFile> OpenData(
      const std::string& data_file_name) const override {
    return OpenExisting(kDataDirectory, data_file_name);
  }

  std::unique_ptr<ResourceFile> CreateTemp(
      const std::string& data_file_name,
      const std::string& token_short_digest) const override {
    if (!file_system_) {
      return nullptr;
    }
    return file_system_->CreateNew(
        kTempDirectory, TempFileName(data_file_name, token_short_digest));
  }

  bool DataExists(const std::string& data_file_name) const override {
    return file_system_ &&
           file_system_->Exists(kDataDirectory, data_file_name);
  }

  bool CommitTemp(const std::string& data_file_name,
                  const std::string& token_short_digest) const override {
    return file_system_ &&
           file_system_->CommitNew(
               kTempDirectory,
               TempFileName(data_file_name, token_short_digest),
               kDataDirectory, data_file_name);
  }

  bool DeleteTemp(const std::string& data_file_name,
                  const std::string& token_short_digest) const override {
    return Delete(kTempDirectory,
                  TempFileName(data_file_name, token_short_digest));
  }

  bool DeleteData(const std::string& data_file_name) const override {
    return Delete(kDataDirectory, data_file_name);
  }

  bool DeleteManifest(const std::string& digest) const override {
    return Delete(kManifestDirectory, digest + kManifestSuffix);
  }

 private:
  std::unique_ptr<ResourceFile> OpenExisting(
      const std::string& directory,
      const std::string& file_name) const {
    if (!file_system_) {
      return nullptr;
    }
    return file_system_->OpenExisting(directory, file_name);
  }

  bool Delete(const std::string& directory,
              const std::string& file_name) const {
    return file_system_ && file_system_->Delete(directory, file_name);
  }

  const std::unique_ptr<ResourceStoreFileSystem> file_system_;
};

}  // namespace

std::shared_ptr<const ResourceStore> CreateResourceStore(
    std::unique_ptr<ResourceStoreFileSystem> file_system) {
  return std::make_shared<CommonResourceStore>(std::move(file_system));
}

}  // namespace nexus_web_resource_scheme
