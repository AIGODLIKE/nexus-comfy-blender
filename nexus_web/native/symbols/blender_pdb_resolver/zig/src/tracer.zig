// Linear data-flow tracing over decoded instructions: abstract register and
// stack-slot values, call-argument recovery, and immediate-argument
// collection. Faithful translation of the C++ value_tracer semantics.

const std = @import("std");
const pe_mod = @import("pe.zig");
const zydis = @import("zydis.zig");

const c = zydis.c;

pub const TraceError = error{OutOfMemory};

pub const ValueKind = enum {
    unknown,
    immediate,
    this,
    arg2,
    arg3,
    arg4,
    backend,
    backend_device_candidate,
};

pub const TrackedValue = struct {
    kind: ValueKind = .unknown,
    immediate: i64 = 0,
    displacement: u32 = 0,
    known_bits: u16 = 64,
};

pub const CallSite = struct {
    call_rva: u32,
    function_begin_rva: u32,
    function_end_rva: u32,
};

pub const CallArguments = struct {
    values: std.AutoHashMapUnmanaged(u8, TrackedValue) = .empty,
};

const RegisterAlias = struct { alias: c.ZydisRegister, canonical: c.ZydisRegister };

const register_aliases = [_]RegisterAlias{
    .{ .alias = c.ZYDIS_REGISTER_AH, .canonical = c.ZYDIS_REGISTER_RAX },
    .{ .alias = c.ZYDIS_REGISTER_CH, .canonical = c.ZYDIS_REGISTER_RCX },
    .{ .alias = c.ZYDIS_REGISTER_DH, .canonical = c.ZYDIS_REGISTER_RDX },
    .{ .alias = c.ZYDIS_REGISTER_BH, .canonical = c.ZYDIS_REGISTER_RBX },
    .{ .alias = c.ZYDIS_REGISTER_AL, .canonical = c.ZYDIS_REGISTER_RAX },
    .{ .alias = c.ZYDIS_REGISTER_AX, .canonical = c.ZYDIS_REGISTER_RAX },
    .{ .alias = c.ZYDIS_REGISTER_EAX, .canonical = c.ZYDIS_REGISTER_RAX },
    .{ .alias = c.ZYDIS_REGISTER_CL, .canonical = c.ZYDIS_REGISTER_RCX },
    .{ .alias = c.ZYDIS_REGISTER_CX, .canonical = c.ZYDIS_REGISTER_RCX },
    .{ .alias = c.ZYDIS_REGISTER_ECX, .canonical = c.ZYDIS_REGISTER_RCX },
    .{ .alias = c.ZYDIS_REGISTER_DL, .canonical = c.ZYDIS_REGISTER_RDX },
    .{ .alias = c.ZYDIS_REGISTER_DX, .canonical = c.ZYDIS_REGISTER_RDX },
    .{ .alias = c.ZYDIS_REGISTER_EDX, .canonical = c.ZYDIS_REGISTER_RDX },
    .{ .alias = c.ZYDIS_REGISTER_BL, .canonical = c.ZYDIS_REGISTER_RBX },
    .{ .alias = c.ZYDIS_REGISTER_BX, .canonical = c.ZYDIS_REGISTER_RBX },
    .{ .alias = c.ZYDIS_REGISTER_EBX, .canonical = c.ZYDIS_REGISTER_RBX },
    .{ .alias = c.ZYDIS_REGISTER_SPL, .canonical = c.ZYDIS_REGISTER_RSP },
    .{ .alias = c.ZYDIS_REGISTER_SP, .canonical = c.ZYDIS_REGISTER_RSP },
    .{ .alias = c.ZYDIS_REGISTER_ESP, .canonical = c.ZYDIS_REGISTER_RSP },
    .{ .alias = c.ZYDIS_REGISTER_BPL, .canonical = c.ZYDIS_REGISTER_RBP },
    .{ .alias = c.ZYDIS_REGISTER_BP, .canonical = c.ZYDIS_REGISTER_RBP },
    .{ .alias = c.ZYDIS_REGISTER_EBP, .canonical = c.ZYDIS_REGISTER_RBP },
    .{ .alias = c.ZYDIS_REGISTER_SIL, .canonical = c.ZYDIS_REGISTER_RSI },
    .{ .alias = c.ZYDIS_REGISTER_SI, .canonical = c.ZYDIS_REGISTER_RSI },
    .{ .alias = c.ZYDIS_REGISTER_ESI, .canonical = c.ZYDIS_REGISTER_RSI },
    .{ .alias = c.ZYDIS_REGISTER_DIL, .canonical = c.ZYDIS_REGISTER_RDI },
    .{ .alias = c.ZYDIS_REGISTER_DI, .canonical = c.ZYDIS_REGISTER_RDI },
    .{ .alias = c.ZYDIS_REGISTER_EDI, .canonical = c.ZYDIS_REGISTER_RDI },
    .{ .alias = c.ZYDIS_REGISTER_R8B, .canonical = c.ZYDIS_REGISTER_R8 },
    .{ .alias = c.ZYDIS_REGISTER_R8W, .canonical = c.ZYDIS_REGISTER_R8 },
    .{ .alias = c.ZYDIS_REGISTER_R8D, .canonical = c.ZYDIS_REGISTER_R8 },
    .{ .alias = c.ZYDIS_REGISTER_R9B, .canonical = c.ZYDIS_REGISTER_R9 },
    .{ .alias = c.ZYDIS_REGISTER_R9W, .canonical = c.ZYDIS_REGISTER_R9 },
    .{ .alias = c.ZYDIS_REGISTER_R9D, .canonical = c.ZYDIS_REGISTER_R9 },
    .{ .alias = c.ZYDIS_REGISTER_R10B, .canonical = c.ZYDIS_REGISTER_R10 },
    .{ .alias = c.ZYDIS_REGISTER_R10W, .canonical = c.ZYDIS_REGISTER_R10 },
    .{ .alias = c.ZYDIS_REGISTER_R10D, .canonical = c.ZYDIS_REGISTER_R10 },
    .{ .alias = c.ZYDIS_REGISTER_R11B, .canonical = c.ZYDIS_REGISTER_R11 },
    .{ .alias = c.ZYDIS_REGISTER_R11W, .canonical = c.ZYDIS_REGISTER_R11 },
    .{ .alias = c.ZYDIS_REGISTER_R11D, .canonical = c.ZYDIS_REGISTER_R11 },
    .{ .alias = c.ZYDIS_REGISTER_R12B, .canonical = c.ZYDIS_REGISTER_R12 },
    .{ .alias = c.ZYDIS_REGISTER_R12W, .canonical = c.ZYDIS_REGISTER_R12 },
    .{ .alias = c.ZYDIS_REGISTER_R12D, .canonical = c.ZYDIS_REGISTER_R12 },
    .{ .alias = c.ZYDIS_REGISTER_R13B, .canonical = c.ZYDIS_REGISTER_R13 },
    .{ .alias = c.ZYDIS_REGISTER_R13W, .canonical = c.ZYDIS_REGISTER_R13 },
    .{ .alias = c.ZYDIS_REGISTER_R13D, .canonical = c.ZYDIS_REGISTER_R13 },
    .{ .alias = c.ZYDIS_REGISTER_R14B, .canonical = c.ZYDIS_REGISTER_R14 },
    .{ .alias = c.ZYDIS_REGISTER_R14W, .canonical = c.ZYDIS_REGISTER_R14 },
    .{ .alias = c.ZYDIS_REGISTER_R14D, .canonical = c.ZYDIS_REGISTER_R14 },
    .{ .alias = c.ZYDIS_REGISTER_R15B, .canonical = c.ZYDIS_REGISTER_R15 },
    .{ .alias = c.ZYDIS_REGISTER_R15W, .canonical = c.ZYDIS_REGISTER_R15 },
    .{ .alias = c.ZYDIS_REGISTER_R15D, .canonical = c.ZYDIS_REGISTER_R15 },
};

pub fn canonicalRegister(reg: c.ZydisRegister) c.ZydisRegister {
    for (register_aliases) |entry| {
        if (entry.alias == reg) return entry.canonical;
    }
    return reg;
}

pub fn isNonvolatileGeneralRegister(reg: c.ZydisRegister) bool {
    const canonical = canonicalRegister(reg);
    return canonical == c.ZYDIS_REGISTER_RBX or canonical == c.ZYDIS_REGISTER_RBP or
        canonical == c.ZYDIS_REGISTER_RSI or canonical == c.ZYDIS_REGISTER_RDI or
        canonical == c.ZYDIS_REGISTER_R12 or canonical == c.ZYDIS_REGISTER_R13 or
        canonical == c.ZYDIS_REGISTER_R14 or canonical == c.ZYDIS_REGISTER_R15;
}

pub fn isRegisterOperand(operand: *const c.ZydisDecodedOperand) bool {
    return operand.type == c.ZYDIS_OPERAND_TYPE_REGISTER;
}

pub fn isImmediateOperand(operand: *const c.ZydisDecodedOperand) bool {
    return operand.type == c.ZYDIS_OPERAND_TYPE_IMMEDIATE;
}

pub fn isMemoryOperand(operand: *const c.ZydisDecodedOperand) bool {
    return operand.type == c.ZYDIS_OPERAND_TYPE_MEMORY;
}

pub fn immediateValue(operand: *const c.ZydisDecodedOperand) i64 {
    return if (operand.payload.imm.is_signed != 0) operand.payload.imm.value.s else @as(i64, @bitCast(operand.payload.imm.value.u));
}

pub fn memoryDisplacement(operand: *const c.ZydisDecodedOperand) ?u32 {
    if (!isMemoryOperand(operand) or operand.payload.mem.disp.has_displacement == 0 or
        operand.payload.mem.disp.value < 0 or operand.payload.mem.disp.value > std.math.maxInt(u32)) return null;
    return @intCast(operand.payload.mem.disp.value);
}

pub fn memoryDisplacementOrZero(operand: *const c.ZydisDecodedOperand) ?u32 {
    if (!isMemoryOperand(operand)) return null;
    if (operand.payload.mem.disp.has_displacement == 0) return 0;
    if (operand.payload.mem.disp.value < 0 or operand.payload.mem.disp.value > std.math.maxInt(u32)) return null;
    return @intCast(operand.payload.mem.disp.value);
}

pub const RegisterMap = std.AutoHashMapUnmanaged(c.ZydisRegister, TrackedValue);
pub const StackMap = std.AutoHashMapUnmanaged(u32, TrackedValue);

pub const TraceState = struct {
    regs: RegisterMap = .empty,
    stack: StackMap = .empty,

    pub fn deinit(self: *TraceState, allocator: std.mem.Allocator) void {
        self.regs.deinit(allocator);
        self.stack.deinit(allocator);
    }
};

/// New layout strategies retain only pre-branch, ABI-preserved provenance.
/// Any possible write kills that provenance permanently for the prefix.
fn isPointerValue(value: TrackedValue) bool {
    return switch (value.kind) {
        .this, .arg2, .backend, .backend_device_candidate => true,
        else => false,
    };
}

fn isHighByteRegister(operand: *const c.ZydisDecodedOperand) bool {
    return isRegisterOperand(operand) and operand.payload.reg.value >= c.ZYDIS_REGISTER_AH and operand.payload.reg.value <= c.ZYDIS_REGISTER_BH;
}

fn conservativeMove(item: *const zydis.DecodedInstruction, state: *const TraceState) ?TrackedValue {
    if (!isMoveMnemonic(item.instruction.mnemonic) or item.instruction.operand_count_visible != 2) return null;
    const dst = &item.operands[0];
    const src = &item.operands[1];
    var known = false;
    var value = moveSourceValue(src, &state.regs, &state.stack, &known);
    if (!known or isHighByteRegister(dst) or isHighByteRegister(src)) return .{};
    value.known_bits = @min(value.known_bits, @min(dst.size, src.size));
    if (isPointerValue(value) and value.known_bits < 64) return .{};
    return value;
}

fn invalidateStackWrites(item: *const zydis.DecodedInstruction, state: *TraceState) void {
    for (item.operands[0..item.instruction.operand_count]) |*operand| {
        if (operand.actions & 0xA == 0) continue;
        if (isRegisterOperand(operand) and canonicalRegister(operand.payload.reg.value) == c.ZYDIS_REGISTER_RSP and item.instruction.mnemonic != c.ZYDIS_MNEMONIC_CALL) {
            state.stack.clearRetainingCapacity();
        }
        if (!isMemoryOperand(operand) or canonicalRegister(operand.payload.mem.base) != c.ZYDIS_REGISTER_RSP) continue;
        const begin = memoryDisplacementOrZero(operand) orelse {
            state.stack.clearRetainingCapacity();
            continue;
        };
        if (operand.payload.mem.index != c.ZYDIS_REGISTER_NONE) {
            state.stack.clearRetainingCapacity();
            continue;
        }
        const end = @as(u64, begin) + @max(@as(u16, 1), operand.size / 8);
        var iter = state.stack.iterator();
        while (iter.next()) |entry| {
            if (entry.key_ptr.* < end and @as(u64, entry.key_ptr.*) + 8 > begin) entry.value_ptr.* = .{};
        }
    }
}

fn applyConservativeMove(allocator: std.mem.Allocator, item: *const zydis.DecodedInstruction, state: *TraceState, moved: ?TrackedValue) TraceError!void {
    if (moved) |value| {
        const dst = &item.operands[0];
        if (isRegisterOperand(dst)) {
            try setReg(allocator, &state.regs, dst.payload.reg.value, value);
        } else if (isMemoryOperand(dst) and dst.payload.mem.base == c.ZYDIS_REGISTER_RSP and dst.payload.mem.index == c.ZYDIS_REGISTER_NONE) {
            if (memoryDisplacementOrZero(dst)) |disp| try state.stack.put(allocator, disp, value);
        }
    }
}

pub const ConservativeTrace = struct {
    state: TraceState = .{},
    preserved: RegisterMap = .empty,
    branched: bool = false,

    pub fn deinit(self: *ConservativeTrace, allocator: std.mem.Allocator) void {
        self.state.deinit(allocator);
        self.preserved.deinit(allocator);
    }

    pub fn step(self: *ConservativeTrace, allocator: std.mem.Allocator, item: *const zydis.DecodedInstruction) TraceError!void {
        const moved = conservativeMove(item, &self.state);
        invalidateStackWrites(item, &self.state);
        const branch = item.instruction.meta.category == c.ZYDIS_CATEGORY_COND_BR or item.instruction.mnemonic == c.ZYDIS_MNEMONIC_JMP;
        if (branch and !self.branched) {
            var iter = self.state.regs.iterator();
            while (iter.next()) |entry| {
                if (isNonvolatileGeneralRegister(@intCast(entry.key_ptr.*))) try self.preserved.put(allocator, entry.key_ptr.*, entry.value_ptr.*);
            }
            self.branched = true;
        }
        for (item.operands[0..item.instruction.operand_count]) |operand| {
            if (operand.type == c.ZYDIS_OPERAND_TYPE_REGISTER and operand.actions & 0xA != 0 and item.instruction.mnemonic != c.ZYDIS_MNEMONIC_CALL) {
                _ = self.preserved.remove(canonicalRegister(operand.payload.reg.value));
            }
        }
        try stepInstructionState(allocator, item, &self.state.regs, &self.state.stack);
        try applyConservativeMove(allocator, item, &self.state, moved);
        const mnemonic = item.instruction.mnemonic;
        const modeled = isMoveMnemonic(mnemonic) or mnemonic == c.ZYDIS_MNEMONIC_LEA or mnemonic == c.ZYDIS_MNEMONIC_XOR or isArithmeticMnemonic(mnemonic) or mnemonic == c.ZYDIS_MNEMONIC_CALL;
        for (item.operands[0..item.instruction.operand_count]) |operand| {
            if (operand.type != c.ZYDIS_OPERAND_TYPE_REGISTER or operand.actions & 0xA == 0) continue;
            const reg = operand.payload.reg.value;
            const value = getReg(&self.state.regs, reg);
            const pointer = isPointerValue(value);
            const narrow_source = isMoveMnemonic(mnemonic) and item.instruction.operand_count_visible >= 2 and item.operands[1].size < 64;
            if (!modeled or (pointer and (operand.size < 64 or narrow_source))) try setReg(allocator, &self.state.regs, reg, .{});
        }
        if (branch) {
            self.state.regs.clearRetainingCapacity();
            self.state.stack.clearRetainingCapacity();
            var iter = self.preserved.iterator();
            while (iter.next()) |entry| try self.state.regs.put(allocator, entry.key_ptr.*, entry.value_ptr.*);
        }
    }
};

pub fn setReg(allocator: std.mem.Allocator, regs: *RegisterMap, reg: c.ZydisRegister, value: TrackedValue) error{OutOfMemory}!void {
    try regs.put(allocator, canonicalRegister(reg), value);
}

pub fn getReg(regs: *const RegisterMap, reg: c.ZydisRegister) TrackedValue {
    return regs.get(canonicalRegister(reg)) orelse .{};
}

pub fn isKnownImmediate(value: TrackedValue, out: *i64) bool {
    if (value.kind != .immediate) return false;
    out.* = value.immediate;
    return true;
}

fn clearVolatileRegisters(allocator: std.mem.Allocator, regs: *RegisterMap) void {
    _ = allocator;
    const volatile_regs = [_]c.ZydisRegister{
        c.ZYDIS_REGISTER_RAX, c.ZYDIS_REGISTER_RCX, c.ZYDIS_REGISTER_RDX,
        c.ZYDIS_REGISTER_R8,  c.ZYDIS_REGISTER_R9,  c.ZYDIS_REGISTER_R10,
        c.ZYDIS_REGISTER_R11,
    };
    for (volatile_regs) |reg| _ = regs.remove(reg);
}

fn applyBackendDisplacement(mnemonic: c.ZydisMnemonic, target: *TrackedValue, rhs: TrackedValue) bool {
    if (target.kind != .backend and target.kind != .backend_device_candidate) return false;
    if ((mnemonic == c.ZYDIS_MNEMONIC_ADD or mnemonic == c.ZYDIS_MNEMONIC_SUB) and
        rhs.immediate >= 0 and rhs.immediate <= std.math.maxInt(u32))
    {
        var displacement: i64 = if (target.kind == .backend_device_candidate) target.displacement else 0;
        displacement += if (mnemonic == c.ZYDIS_MNEMONIC_ADD) rhs.immediate else -rhs.immediate;
        if (displacement >= 0 and displacement <= std.math.maxInt(u32)) {
            target.kind = .backend_device_candidate;
            target.displacement = @intCast(displacement);
            return true;
        }
    }
    target.* = .{};
    return true;
}

fn applyImmediateArithmetic(mnemonic: c.ZydisMnemonic, target: *TrackedValue, rhs: TrackedValue) void {
    switch (mnemonic) {
        c.ZYDIS_MNEMONIC_ADD => target.immediate = @bitCast(@as(u64, @bitCast(target.immediate)) +% @as(u64, @bitCast(rhs.immediate))),
        c.ZYDIS_MNEMONIC_SUB => target.immediate = @bitCast(@as(u64, @bitCast(target.immediate)) -% @as(u64, @bitCast(rhs.immediate))),
        c.ZYDIS_MNEMONIC_AND => target.immediate &= rhs.immediate,
        c.ZYDIS_MNEMONIC_OR => target.immediate |= rhs.immediate,
        c.ZYDIS_MNEMONIC_SHL => {
            if (rhs.immediate < 0 or rhs.immediate >= 64) {
                target.* = .{};
                return;
            }
            target.immediate = @bitCast(@as(u64, @bitCast(target.immediate)) << @intCast(rhs.immediate));
        },
        c.ZYDIS_MNEMONIC_SHR => {
            if (rhs.immediate < 0 or rhs.immediate >= 64) {
                target.* = .{};
                return;
            }
            target.immediate = @bitCast(@as(u64, @bitCast(target.immediate)) >> @intCast(rhs.immediate));
        },
        else => target.* = .{},
    }
}

fn applyArithmetic(mnemonic: c.ZydisMnemonic, target: *TrackedValue, rhs: TrackedValue) void {
    if (rhs.kind != .immediate) {
        target.* = .{};
        return;
    }
    if (applyBackendDisplacement(mnemonic, target, rhs)) return;
    if (target.kind != .immediate) {
        target.* = .{};
        return;
    }
    applyImmediateArithmetic(mnemonic, target, rhs);
}

fn isWideStoreMnemonic(mnemonic: c.ZydisMnemonic) bool {
    return switch (mnemonic) {
        c.ZYDIS_MNEMONIC_MOVAPS,
        c.ZYDIS_MNEMONIC_MOVDQU,
        c.ZYDIS_MNEMONIC_MOVUPS,
        c.ZYDIS_MNEMONIC_VMOVAPS,
        c.ZYDIS_MNEMONIC_VMOVDQU,
        c.ZYDIS_MNEMONIC_VMOVDQU16,
        c.ZYDIS_MNEMONIC_VMOVDQU32,
        c.ZYDIS_MNEMONIC_VMOVDQU64,
        c.ZYDIS_MNEMONIC_VMOVDQU8,
        c.ZYDIS_MNEMONIC_VMOVUPS,
        => true,
        else => false,
    };
}

fn markUnknownStackWrite(allocator: std.mem.Allocator, operand: *const c.ZydisDecodedOperand, stack: *StackMap) TraceError!void {
    if (!isMemoryOperand(operand) or canonicalRegister(operand.payload.mem.base) != c.ZYDIS_REGISTER_RSP) return;
    const disp = memoryDisplacement(operand) orelse return;
    const byte_count = @max(@as(u32, 1), operand.size / 8);
    var offset: u32 = 0;
    while (offset < byte_count) : (offset += 8) {
        const slot = std.math.add(u32, disp, offset) catch return;
        try stack.put(allocator, slot, .{});
    }
}

fn stepControlFlowInstruction(
    allocator: std.mem.Allocator,
    item: *const zydis.DecodedInstruction,
    regs: *RegisterMap,
    stack: *StackMap,
) TraceError!bool {
    const mnemonic = item.instruction.mnemonic;
    const dst = &item.operands[0];
    if (item.instruction.meta.category == c.ZYDIS_CATEGORY_COND_BR) {
        regs.clearRetainingCapacity();
        stack.clearRetainingCapacity();
        return true;
    }
    if (mnemonic == c.ZYDIS_MNEMONIC_CALL) {
        clearVolatileRegisters(allocator, regs);
        return true;
    }
    if (item.instruction.meta.category == c.ZYDIS_CATEGORY_CMOV) {
        if (isRegisterOperand(dst)) {
            try setReg(allocator, regs, dst.payload.reg.value, .{});
        } else {
            try markUnknownStackWrite(allocator, dst, stack);
        }
        return true;
    }
    if (isWideStoreMnemonic(mnemonic) and isMemoryOperand(dst)) {
        try markUnknownStackWrite(allocator, dst, stack);
        return true;
    }
    return false;
}

fn isMoveMnemonic(mnemonic: c.ZydisMnemonic) bool {
    return mnemonic == c.ZYDIS_MNEMONIC_MOV or
        mnemonic == c.ZYDIS_MNEMONIC_MOVZX or
        mnemonic == c.ZYDIS_MNEMONIC_MOVSX or
        mnemonic == c.ZYDIS_MNEMONIC_MOVSXD;
}

fn moveSourceValue(
    src: *const c.ZydisDecodedOperand,
    regs: *const RegisterMap,
    stack: *const StackMap,
    known: *bool,
) TrackedValue {
    var value: TrackedValue = .{};
    if (isRegisterOperand(src)) {
        known.* = true;
        return getReg(regs, src.payload.reg.value);
    }
    if (isImmediateOperand(src)) {
        value.kind = .immediate;
        value.immediate = immediateValue(src);
        known.* = true;
        return value;
    }
    if (isMemoryOperand(src) and canonicalRegister(src.payload.mem.base) == c.ZYDIS_REGISTER_RSP) {
        const disp = memoryDisplacement(src);
        if (disp != null) {
            if (stack.get(disp.?)) |found| {
                known.* = true;
                return found;
            }
        }
    }
    return value;
}

fn stepMoveInstruction(
    allocator: std.mem.Allocator,
    mnemonic: c.ZydisMnemonic,
    dst: *const c.ZydisDecodedOperand,
    src: *const c.ZydisDecodedOperand,
    regs: *RegisterMap,
    stack: *StackMap,
) TraceError!bool {
    if (!isMoveMnemonic(mnemonic)) return false;
    var known = false;
    const value = moveSourceValue(src, regs, stack, &known);
    if (isRegisterOperand(dst)) {
        try setReg(allocator, regs, dst.payload.reg.value, if (known) value else .{});
        return true;
    }
    if (isMemoryOperand(dst) and canonicalRegister(dst.payload.mem.base) == c.ZYDIS_REGISTER_RSP) {
        if (dst.size > 64) {
            try markUnknownStackWrite(allocator, dst, stack);
            return true;
        }
        if (memoryDisplacement(dst)) |disp| {
            try stack.put(allocator, disp, if (known) value else .{});
        }
    }
    return true;
}

fn stepLeaInstruction(
    allocator: std.mem.Allocator,
    mnemonic: c.ZydisMnemonic,
    dst: *const c.ZydisDecodedOperand,
    src: *const c.ZydisDecodedOperand,
    regs: *RegisterMap,
) TraceError!bool {
    if (mnemonic != c.ZYDIS_MNEMONIC_LEA or !isRegisterOperand(dst) or !isMemoryOperand(src)) return false;
    var base = getReg(regs, src.payload.mem.base);
    if (base.kind == .immediate and src.payload.mem.index == c.ZYDIS_REGISTER_NONE) {
        base.immediate = std.math.add(
            i64,
            base.immediate,
            if (src.payload.mem.disp.has_displacement != 0) src.payload.mem.disp.value else 0,
        ) catch {
            base = .{};
            try setReg(allocator, regs, dst.payload.reg.value, base);
            return true;
        };
        try setReg(allocator, regs, dst.payload.reg.value, base);
        return true;
    }
    if (base.kind == .backend and src.payload.mem.index == c.ZYDIS_REGISTER_NONE and
        src.payload.mem.disp.has_displacement != 0 and src.payload.mem.disp.value >= 0 and
        src.payload.mem.disp.value <= std.math.maxInt(u32))
    {
        const candidate: TrackedValue = .{
            .kind = .backend_device_candidate,
            .displacement = @intCast(src.payload.mem.disp.value),
        };
        try setReg(allocator, regs, dst.payload.reg.value, candidate);
        return true;
    }
    try setReg(allocator, regs, dst.payload.reg.value, .{});
    return true;
}

fn stepZeroingXorInstruction(
    allocator: std.mem.Allocator,
    mnemonic: c.ZydisMnemonic,
    dst: *const c.ZydisDecodedOperand,
    src: *const c.ZydisDecodedOperand,
    regs: *RegisterMap,
) TraceError!bool {
    if (mnemonic != c.ZYDIS_MNEMONIC_XOR or !isRegisterOperand(dst) or !isRegisterOperand(src) or
        canonicalRegister(dst.payload.reg.value) != canonicalRegister(src.payload.reg.value)) return false;
    try setReg(allocator, regs, dst.payload.reg.value, .{ .kind = .immediate, .immediate = 0 });
    return true;
}

fn isArithmeticMnemonic(mnemonic: c.ZydisMnemonic) bool {
    return mnemonic == c.ZYDIS_MNEMONIC_ADD or
        mnemonic == c.ZYDIS_MNEMONIC_SUB or
        mnemonic == c.ZYDIS_MNEMONIC_AND or mnemonic == c.ZYDIS_MNEMONIC_OR or
        mnemonic == c.ZYDIS_MNEMONIC_SHL or mnemonic == c.ZYDIS_MNEMONIC_SHR;
}

fn stepArithmeticInstruction(
    allocator: std.mem.Allocator,
    mnemonic: c.ZydisMnemonic,
    dst: *const c.ZydisDecodedOperand,
    src: *const c.ZydisDecodedOperand,
    regs: *RegisterMap,
) TraceError!void {
    if (!isArithmeticMnemonic(mnemonic) or !isRegisterOperand(dst)) return;
    var target = getReg(regs, dst.payload.reg.value);
    var rhs: TrackedValue = .{};
    var known_rhs = false;
    if (isImmediateOperand(src)) {
        rhs.kind = .immediate;
        rhs.immediate = immediateValue(src);
        known_rhs = true;
    } else if (isRegisterOperand(src)) {
        rhs = getReg(regs, src.payload.reg.value);
        known_rhs = true;
    }
    if (known_rhs) {
        applyArithmetic(mnemonic, &target, rhs);
    } else {
        target = .{};
    }
    try setReg(allocator, regs, dst.payload.reg.value, target);
}

pub fn stepInstructionState(
    allocator: std.mem.Allocator,
    item: *const zydis.DecodedInstruction,
    regs: *RegisterMap,
    stack: *StackMap,
) TraceError!void {
    if (item.instruction.operand_count_visible == 0) return;
    const mnemonic = item.instruction.mnemonic;
    const dst = &item.operands[0];
    const src = if (item.instruction.operand_count_visible > 1) &item.operands[1] else &item.operands[0];
    if (try stepControlFlowInstruction(allocator, item, regs, stack)) return;
    if (try stepMoveInstruction(allocator, mnemonic, dst, src, regs, stack)) return;
    if (try stepLeaInstruction(allocator, mnemonic, dst, src, regs)) return;
    if (try stepZeroingXorInstruction(allocator, mnemonic, dst, src, regs)) return;
    try stepArithmeticInstruction(allocator, mnemonic, dst, src, regs);
}

/// Find all `call rel32` sites targeting `target_rva`, each paired with its
/// host function range from .pdata (with the documented [rva, rva+512)
/// fallback when no range covers the site).
pub fn findRel32CallSites(
    image: *const pe_mod.PeImage,
    allocator: std.mem.Allocator,
    target_rva: u32,
) error{ OutOfMemory, Overflow }![]CallSite {
    var sites: std.ArrayList(CallSite) = .empty;
    errdefer sites.deinit(allocator);
    for (image.sections) |*sec| {
        if (!sec.isExecutable()) continue;
        const span = @min(sec.raw_size, sec.virtual_size);
        const sec_bytes = image.readRvaBytes(sec.virtual_address, span) catch continue;
        var i: usize = 0;
        while (i + 5 <= sec_bytes.len) : (i += 1) {
            if (sec_bytes[i] != 0xE8) continue;
            const rel = std.mem.readInt(i32, sec_bytes[i..][1..5], .little);
            const site_rva = std.math.add(u32, sec.virtual_address, @as(u32, @intCast(i))) catch return error.Overflow;
            const next_rva = std.math.add(u32, site_rva, 5) catch return error.Overflow;
            const dest = @as(i64, next_rva) + rel;
            if (dest < 0 or dest != target_rva) continue;
            if (sites.items.len >= @import("limits.zig").max_call_sites) return error.Overflow;
            const range = image.functionRangeForRva(site_rva);
            try sites.append(allocator, .{
                .call_rva = site_rva,
                .function_begin_rva = range.start,
                .function_end_rva = range.end,
            });
        }
    }
    return sites.toOwnedSlice(allocator);
}

pub fn traceArgumentsAtCall(
    image: *const pe_mod.PeImage,
    allocator: std.mem.Allocator,
    site: CallSite,
) TraceError!?CallArguments {
    const function_span: usize = if (site.function_end_rva > site.function_begin_rva) site.function_end_rva - site.function_begin_rva else 0;
    const call_coverage: usize = if (site.call_rva >= site.function_begin_rva) site.call_rva - site.function_begin_rva + 64 else 4096;
    const max_bytes = @max(@as(usize, 4096), @max(call_coverage, function_span));
    const decoded = zydis.decodeRange(image, allocator, site.function_begin_rva, site.function_end_rva, max_bytes, false) catch |err| switch (err) {
        error.OutOfMemory => return error.OutOfMemory,
        else => return null,
    };
    defer allocator.free(decoded);
    var state: TraceState = .{};
    defer state.deinit(allocator);
    for (decoded) |*item| {
        if (item.rva == site.call_rva) {
            var args: CallArguments = .{};
            errdefer args.values.deinit(allocator);
            try args.values.put(allocator, 1, getReg(&state.regs, c.ZYDIS_REGISTER_RCX));
            try args.values.put(allocator, 2, getReg(&state.regs, c.ZYDIS_REGISTER_RDX));
            try args.values.put(allocator, 3, getReg(&state.regs, c.ZYDIS_REGISTER_R8));
            try args.values.put(allocator, 4, getReg(&state.regs, c.ZYDIS_REGISTER_R9));
            if (state.stack.get(0x20)) |fifth| try args.values.put(allocator, 5, fifth);
            if (state.stack.get(0x28)) |sixth| try args.values.put(allocator, 6, sixth);
            return args;
        }
        try stepInstructionState(allocator, item, &state.regs, &state.stack);
    }
    return null;
}

pub const ImmediateValues = struct {
    values: []i64,
    sites: []CallSite,

    pub fn deinit(self: *ImmediateValues, allocator: std.mem.Allocator) void {
        allocator.free(self.values);
        allocator.free(self.sites);
    }
};

pub fn collectImmediateArgumentValues(
    image: *const pe_mod.PeImage,
    allocator: std.mem.Allocator,
    target_rva: u32,
    arg_index: u8,
) TraceError!ImmediateValues {
    var values: std.ArrayList(i64) = .empty;
    var evidence: std.ArrayList(CallSite) = .empty;
    errdefer values.deinit(allocator);
    errdefer evidence.deinit(allocator);
    const sites = findRel32CallSites(image, allocator, target_rva) catch {
        return .{ .values = try values.toOwnedSlice(allocator), .sites = try evidence.toOwnedSlice(allocator) };
    };
    defer allocator.free(sites);
    for (sites) |site| {
        var args = (try traceArgumentsAtCall(image, allocator, site)) orelse continue;
        defer args.values.deinit(allocator);
        const found = args.values.get(arg_index) orelse continue;
        var value: i64 = 0;
        if (isKnownImmediate(found, &value)) {
            try values.append(allocator, value);
            evidence.append(allocator, site) catch {
                _ = values.pop();
                return error.OutOfMemory;
            };
        }
    }
    return .{
        .values = try values.toOwnedSlice(allocator),
        .sites = try evidence.toOwnedSlice(allocator),
    };
}
