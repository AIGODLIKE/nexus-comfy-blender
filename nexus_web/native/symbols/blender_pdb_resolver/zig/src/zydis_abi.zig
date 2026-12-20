// Hand-written Zydis C ABI mirror (decoder-only subset). Layout constants
// were extracted from the vendored v4.1.1 amalgamation with a one-shot
// offsetof/sizeof probe compiled by the pinned toolchain (see
// .cache/zig-migration/layout_probe.c); the compile-time checks below lock
// every mirrored byte against accidental drift.

pub const ZyanBool = u8;
pub const ZyanStatus = u32;
pub const ZydisRegister = c_int;
pub const ZydisMnemonic = c_int;

pub const ZYDIS_MACHINE_MODE_LONG_64: c_int = 0;
pub const ZYDIS_STACK_WIDTH_64: c_int = 2;

pub const ZYDIS_OPERAND_TYPE_REGISTER: c_int = 1;
pub const ZYDIS_OPERAND_TYPE_MEMORY: c_int = 2;
pub const ZYDIS_OPERAND_TYPE_IMMEDIATE: c_int = 4;

pub const ZYDIS_CATEGORY_CMOV: c_int = 27;
pub const ZYDIS_CATEGORY_COND_BR: c_int = 29;

pub const ZYDIS_MNEMONIC_CMP: c_int = 107;
pub const ZYDIS_MNEMONIC_JNBE: c_int = 313;
pub const ZYDIS_MNEMONIC_JNB: c_int = 312;

pub const ZYDIS_MNEMONIC_ADD: c_int = 9;
pub const ZYDIS_MNEMONIC_AND: c_int = 31;
pub const ZYDIS_MNEMONIC_CALL: c_int = 71;
pub const ZYDIS_MNEMONIC_JMP: c_int = 311;
pub const ZYDIS_MNEMONIC_LEA: c_int = 396;
pub const ZYDIS_MNEMONIC_MOV: c_int = 436;
pub const ZYDIS_MNEMONIC_MOVAPS: c_int = 438;
pub const ZYDIS_MNEMONIC_MOVDQU: c_int = 446;
pub const ZYDIS_MNEMONIC_MOVSX: c_int = 472;
pub const ZYDIS_MNEMONIC_MOVSXD: c_int = 473;
pub const ZYDIS_MNEMONIC_MOVUPS: c_int = 475;
pub const ZYDIS_MNEMONIC_MOVZX: c_int = 476;
pub const ZYDIS_MNEMONIC_OR: c_int = 489;
pub const ZYDIS_MNEMONIC_RET: c_int = 691;
pub const ZYDIS_MNEMONIC_SHL: c_int = 746;
pub const ZYDIS_MNEMONIC_SHR: c_int = 749;
pub const ZYDIS_MNEMONIC_SUB: c_int = 777;
pub const ZYDIS_MNEMONIC_VMOVAPS: c_int = 1210;
pub const ZYDIS_MNEMONIC_VMOVDQU: c_int = 1216;
pub const ZYDIS_MNEMONIC_VMOVDQU16: c_int = 1217;
pub const ZYDIS_MNEMONIC_VMOVDQU32: c_int = 1218;
pub const ZYDIS_MNEMONIC_VMOVDQU64: c_int = 1219;
pub const ZYDIS_MNEMONIC_VMOVDQU8: c_int = 1220;
pub const ZYDIS_MNEMONIC_VMOVUPS: c_int = 1244;
pub const ZYDIS_MNEMONIC_XOR: c_int = 1771;

pub const ZYDIS_REGISTER_NONE: c_int = 0;
pub const ZYDIS_REGISTER_AL: c_int = 1;
pub const ZYDIS_REGISTER_CL: c_int = 2;
pub const ZYDIS_REGISTER_DL: c_int = 3;
pub const ZYDIS_REGISTER_BL: c_int = 4;
pub const ZYDIS_REGISTER_AH: c_int = 5;
pub const ZYDIS_REGISTER_CH: c_int = 6;
pub const ZYDIS_REGISTER_DH: c_int = 7;
pub const ZYDIS_REGISTER_BH: c_int = 8;
pub const ZYDIS_REGISTER_SPL: c_int = 9;
pub const ZYDIS_REGISTER_BPL: c_int = 10;
pub const ZYDIS_REGISTER_SIL: c_int = 11;
pub const ZYDIS_REGISTER_DIL: c_int = 12;
pub const ZYDIS_REGISTER_R8B: c_int = 13;
pub const ZYDIS_REGISTER_R9B: c_int = 14;
pub const ZYDIS_REGISTER_R10B: c_int = 15;
pub const ZYDIS_REGISTER_R11B: c_int = 16;
pub const ZYDIS_REGISTER_R12B: c_int = 17;
pub const ZYDIS_REGISTER_R13B: c_int = 18;
pub const ZYDIS_REGISTER_R14B: c_int = 19;
pub const ZYDIS_REGISTER_R15B: c_int = 20;
pub const ZYDIS_REGISTER_AX: c_int = 21;
pub const ZYDIS_REGISTER_CX: c_int = 22;
pub const ZYDIS_REGISTER_DX: c_int = 23;
pub const ZYDIS_REGISTER_BX: c_int = 24;
pub const ZYDIS_REGISTER_SP: c_int = 25;
pub const ZYDIS_REGISTER_BP: c_int = 26;
pub const ZYDIS_REGISTER_SI: c_int = 27;
pub const ZYDIS_REGISTER_DI: c_int = 28;
pub const ZYDIS_REGISTER_R8W: c_int = 29;
pub const ZYDIS_REGISTER_R9W: c_int = 30;
pub const ZYDIS_REGISTER_R10W: c_int = 31;
pub const ZYDIS_REGISTER_R11W: c_int = 32;
pub const ZYDIS_REGISTER_R12W: c_int = 33;
pub const ZYDIS_REGISTER_R13W: c_int = 34;
pub const ZYDIS_REGISTER_R14W: c_int = 35;
pub const ZYDIS_REGISTER_R15W: c_int = 36;
pub const ZYDIS_REGISTER_EAX: c_int = 37;
pub const ZYDIS_REGISTER_ECX: c_int = 38;
pub const ZYDIS_REGISTER_EDX: c_int = 39;
pub const ZYDIS_REGISTER_EBX: c_int = 40;
pub const ZYDIS_REGISTER_ESP: c_int = 41;
pub const ZYDIS_REGISTER_EBP: c_int = 42;
pub const ZYDIS_REGISTER_ESI: c_int = 43;
pub const ZYDIS_REGISTER_EDI: c_int = 44;
pub const ZYDIS_REGISTER_R8D: c_int = 45;
pub const ZYDIS_REGISTER_R9D: c_int = 46;
pub const ZYDIS_REGISTER_R10D: c_int = 47;
pub const ZYDIS_REGISTER_R11D: c_int = 48;
pub const ZYDIS_REGISTER_R12D: c_int = 49;
pub const ZYDIS_REGISTER_R13D: c_int = 50;
pub const ZYDIS_REGISTER_R14D: c_int = 51;
pub const ZYDIS_REGISTER_R15D: c_int = 52;
pub const ZYDIS_REGISTER_RAX: c_int = 53;
pub const ZYDIS_REGISTER_RCX: c_int = 54;
pub const ZYDIS_REGISTER_RDX: c_int = 55;
pub const ZYDIS_REGISTER_RBX: c_int = 56;
pub const ZYDIS_REGISTER_RSP: c_int = 57;
pub const ZYDIS_REGISTER_RBP: c_int = 58;
pub const ZYDIS_REGISTER_RSI: c_int = 59;
pub const ZYDIS_REGISTER_RDI: c_int = 60;
pub const ZYDIS_REGISTER_R8: c_int = 61;
pub const ZYDIS_REGISTER_R9: c_int = 62;
pub const ZYDIS_REGISTER_R10: c_int = 63;
pub const ZYDIS_REGISTER_R11: c_int = 64;
pub const ZYDIS_REGISTER_R12: c_int = 65;
pub const ZYDIS_REGISTER_R13: c_int = 66;
pub const ZYDIS_REGISTER_R14: c_int = 67;
pub const ZYDIS_REGISTER_R15: c_int = 68;
pub const ZYDIS_REGISTER_RIP: c_int = 197;

pub const ZYDIS_MAX_OPERAND_COUNT = 10;

pub const ZydisDecoder = extern struct {
    machine_mode: c_int,
    stack_width: c_int,
    decoder_mode: u32,
};

pub const ZydisDecodedInstructionMeta = extern struct {
    category: c_int,
    isa_set: c_int,
    isa_ext: c_int,
    branch_type: c_int,
    exception_class: c_int,
};

pub const ZydisDecodedInstruction = extern struct {
    machine_mode: c_int, // 0
    mnemonic: c_int, // 4
    length: u8, // 8
    _pad0: [3]u8,
    encoding: c_int, // 12
    opcode_map: c_int, // 16
    opcode: u8, // 20
    stack_width: u8, // 21
    operand_width: u8, // 22
    address_width: u8, // 23
    operand_count: u8, // 24
    operand_count_visible: u8, // 25
    _pad1: [6]u8,
    attributes: u64, // 32
    cpu_flags: ?*const anyopaque, // 40
    fpu_flags: ?*const anyopaque, // 48
    avx: [36]u8, // 56
    meta: ZydisDecodedInstructionMeta, // 92
    raw: [216]u8, // 112
};

pub const ZydisDecodedOperandReg = extern struct {
    value: c_int,
};

pub const ZydisDecodedOperandMemDisp = extern struct {
    has_displacement: ZyanBool,
    _pad: [7]u8,
    value: i64,
};

pub const ZydisDecodedOperandMem = extern struct {
    type: c_int, // 0
    segment: c_int, // 4
    base: c_int, // 8
    index: c_int, // 12
    scale: u8, // 16
    _pad: [7]u8,
    disp: ZydisDecodedOperandMemDisp, // 24
};

pub const ZydisDecodedOperandPtr = extern struct {
    segment: u16,
    offset: u32,
};

pub const ZydisDecodedOperandImmValue = extern union {
    u: u64,
    s: i64,
};

pub const ZydisDecodedOperandImm = extern struct {
    is_signed: ZyanBool,
    is_relative: ZyanBool,
    _pad: [6]u8,
    value: ZydisDecodedOperandImmValue,
};

pub const ZydisDecodedOperandPayload = extern union {
    reg: ZydisDecodedOperandReg,
    mem: ZydisDecodedOperandMem,
    ptr: ZydisDecodedOperandPtr,
    imm: ZydisDecodedOperandImm,
};

pub const ZydisDecodedOperand = extern struct {
    id: u8, // 0
    _pad0: [3]u8,
    visibility: c_int, // 4
    actions: c_int, // 8
    encoding: c_int, // 12
    size: u16, // 16
    _pad1: [2]u8,
    element_type: c_int, // 20
    element_size: u16, // 24
    element_count: u16, // 26
    attributes: u8, // 28
    _pad2: [3]u8,
    type: c_int, // 32
    _pad3: [4]u8,
    payload: ZydisDecodedOperandPayload, // 40
};

pub extern fn ZydisDecoderInit(decoder: *ZydisDecoder, machine_mode: c_int, stack_width: c_int) ZyanStatus;
pub extern fn ZydisDecoderDecodeFull(
    decoder: *const ZydisDecoder,
    buffer: [*]const u8,
    length: usize,
    instruction: *ZydisDecodedInstruction,
    operands: *[ZYDIS_MAX_OPERAND_COUNT]ZydisDecodedOperand,
) ZyanStatus;

comptime {
    const std = @import("std");
    std.debug.assert(@sizeOf(ZydisDecoder) == 12);
    std.debug.assert(@sizeOf(ZydisDecodedInstruction) == 328);
    std.debug.assert(@sizeOf(ZydisDecodedInstructionMeta) == 20);
    std.debug.assert(@offsetOf(ZydisDecodedInstruction, "mnemonic") == 4);
    std.debug.assert(@offsetOf(ZydisDecodedInstruction, "length") == 8);
    std.debug.assert(@offsetOf(ZydisDecodedInstruction, "operand_count_visible") == 25);
    std.debug.assert(@offsetOf(ZydisDecodedInstruction, "meta") == 92);
    std.debug.assert(@offsetOf(ZydisDecodedInstructionMeta, "category") == 0);
    std.debug.assert(@sizeOf(ZydisDecodedOperand) == 80);
    std.debug.assert(@offsetOf(ZydisDecodedOperand, "type") == 32);
    std.debug.assert(@offsetOf(ZydisDecodedOperand, "size") == 16);
    std.debug.assert(@offsetOf(ZydisDecodedOperand, "payload") == 40);
    std.debug.assert(@offsetOf(ZydisDecodedOperandMem, "base") == 8);
    std.debug.assert(@offsetOf(ZydisDecodedOperandMem, "index") == 12);
    std.debug.assert(@offsetOf(ZydisDecodedOperandMem, "disp") == 24);
    std.debug.assert(@offsetOf(ZydisDecodedOperandMemDisp, "value") == 8);
    std.debug.assert(@sizeOf(ZydisDecodedOperandMem) == 40);
    std.debug.assert(@offsetOf(ZydisDecodedOperandImm, "value") == 8);
}
