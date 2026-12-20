// Hard bounds for all untrusted-input-derived sizes and counts. Every limit
// is checked before allocation or indexing; exceeding any of them is a
// structured failure, never an overflow, panic, or unbounded loop.

pub const max_file_size: u64 = 1 << 30; // 1 GiB, far above official ~125 MB PDBs
pub const max_msf_blocks: u32 = 1 << 20; // 4 GiB at 4 KiB blocks, far above real files
pub const max_streams: u32 = 1 << 16;
pub const max_stream_bytes: u64 = 384 << 20; // per-stream materialization cap
pub const max_modules: u32 = 1 << 15; // official samples have ~4-6k modules
pub const max_symbol_records_per_stream: u32 = 1 << 22;
pub const max_symbol_record_bytes: u32 = 1 << 16; // CodeView records are far smaller
pub const max_symbol_name_bytes: u32 = 4096;
pub const max_pe_sections: u32 = 96;
pub const max_cached_section_bytes: u64 = 384 << 20;
pub const max_cached_image_bytes: u64 = 512 << 20;
pub const max_pdata_entries: u32 = 1 << 21;
pub const max_decode_bytes_per_function: u64 = 32768;
pub const max_call_sites: u32 = 1 << 20;
pub const msf_block_size_supported: u32 = 4096;
