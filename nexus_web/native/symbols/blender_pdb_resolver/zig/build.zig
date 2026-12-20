const std = @import("std");

// Official build inputs are pinned by toolchain.json; the build never probes
// the host for MSVC, Windows SDK, or another Zig installation.

pub fn build(b: *std.Build) void {
    const target = b.resolveTargetQuery(.{
        .cpu_arch = .x86_64,
        .os_tag = .windows,
        .abi = .gnu,
        // Blender 5.1+ minimum requirement is SSE4.2; x86_64_v2 covers it
        // without enabling build-host-specific newer instruction sets.
        .cpu_model = .{ .explicit = &std.Target.x86.cpu.x86_64_v2 },
    });
    const optimize: std.builtin.OptimizeMode = .ReleaseSafe;

    const zydis_flags: []const []const u8 = &.{
        "-std=c11",
        // The vendored amalgamation was generated from the pinned upstream
        // commit with encoder/formatter/disassembler sources excluded
        // (CMake ZYDIS_FEATURE_ENCODER/FORMATTER=OFF semantics).
        // ZYDIS_DISABLE_FORMATTER is intentionally not set: the amalgamated
        // header inlines Zycore/String.h inside the Formatter.h guard, so
        // disabling the formatter would also remove ZyanString. Unused
        // formatter declarations are harmless; linker section GC plus the
        // artifact audit verify no formatter code remains in the EXE.
        "-DZYDIS_DISABLE_ENCODER",
        "-DZYDIS_STATIC_BUILD",
        "-DZYCORE_STATIC_BUILD",
        "-ffunction-sections",
        "-fdata-sections",
    };

    const exe_mod = b.createModule(.{
        .root_source_file = b.path("src/main.zig"),
        .target = target,
        .optimize = optimize,
        // Zycore's String/Format helpers need libc symbols; the pinned Zig
        // distribution statically supplies its own MinGW runtime, so no
        // external MinGW/MSVC runtime DLL dependency is produced.
        .link_libc = true,
        .single_threaded = true,
    });
    exe_mod.addIncludePath(b.path("vendor/zydis"));
    exe_mod.addCSourceFile(.{
        .file = b.path("vendor/zydis/Zydis.c"),
        .flags = zydis_flags,
    });
    exe_mod.addWin32ResourceFile(.{
        .file = b.path("app.rc"),
    });

    const exe = b.addExecutable(.{
        .name = "blender_symbol_extractor",
        .root_module = exe_mod,
    });
    // Never probe MSVC include directories for the resource compiler.
    exe.rc_includes = .none;
    exe.link_gc_sections = true;
    // Reproducible builds: no embedded build id, no debug directories, no
    // self-generated PDB/RSDS payload leaking build-machine randomness.
    exe.build_id = .none;
    exe.root_module.strip = true;
    b.installArtifact(exe);

    const run_step = b.step("run", "Run the extractor");
    const run_cmd = b.addRunArtifact(exe);
    run_cmd.step.dependOn(b.getInstallStep());
    if (b.args) |args| run_cmd.addArgs(args);
    run_step.dependOn(&run_cmd.step);

    const unit_tests = b.addTest(.{
        .root_module = b.createModule(.{
            .root_source_file = b.path("src/tests.zig"),
            .target = b.resolveTargetQuery(.{}),
            .optimize = optimize,
        }),
    });
    unit_tests.root_module.link_libc = true;
    unit_tests.root_module.addIncludePath(b.path("vendor/zydis"));
    unit_tests.root_module.addCSourceFile(.{ .file = b.path("vendor/zydis/Zydis.c"), .flags = zydis_flags });
    const run_tests = b.addRunArtifact(unit_tests);
    const test_step = b.step("test", "Run host unit tests");
    test_step.dependOn(&run_tests.step);
}
