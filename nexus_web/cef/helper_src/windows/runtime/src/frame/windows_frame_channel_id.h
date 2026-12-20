#ifndef NEXUS_WEB_UI_RUNTIME_WINDOWS_FRAME_CHANNEL_ID_H_
#define NEXUS_WEB_UI_RUNTIME_WINDOWS_FRAME_CHANNEL_ID_H_

#include <string>

// Parses a Windows shared-memory frame channel id
// ("<prefix><slot_suffix>:<epoch>") into its slot suffix and epoch parts. Both
// helper and native derive the same kernel object names and per-session frame
// key from these parts without trusting host-supplied paths.
bool ParseWindowsFrameChannel(const std::string& channel_id,
                              std::string* slot_suffix,
                              std::string* epoch);

// Replaces characters that are unsafe in Windows kernel object names.
std::string SanitizeFrameObjectPart(const std::string& value);

// Builds the wide kernel object name for one frame kind, slot, and epoch.
std::wstring BuildFrameObjectName(const char* kind,
                                  const std::string& slot_suffix,
                                  const std::string& epoch);

#endif  // NEXUS_WEB_UI_RUNTIME_WINDOWS_FRAME_CHANNEL_ID_H_
