#ifndef NEXUS_WEB_HELPER_COMMON_CONTRACT_FRAME_CHANNEL_H_
#define NEXUS_WEB_HELPER_COMMON_CONTRACT_FRAME_CHANNEL_H_

#include <string>

struct FrameChannelConfig {
  std::string transport;
  std::string channel_id;
  std::string auth_token;
  std::string broker_service;
  std::string frame_file;
};

#endif  // NEXUS_WEB_HELPER_COMMON_CONTRACT_FRAME_CHANNEL_H_
