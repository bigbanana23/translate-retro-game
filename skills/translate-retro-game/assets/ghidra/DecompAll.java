// Stand-alone Ghidra driver (no OSGi scripts, works on JDK 25): marks .pdata functions, decompiles all.
// Args: PROJECT_DIR PROJECT_NAME PROGRAM OUTFILE THREADS
import ghidra.*;
import ghidra.base.project.GhidraProject;
import ghidra.app.cmd.disassemble.DisassembleCommand;
import ghidra.app.cmd.function.CreateFunctionCmd;
import ghidra.app.decompiler.*;
import ghidra.framework.*;
import ghidra.program.model.address.*;
import ghidra.program.model.listing.*;
import ghidra.program.model.mem.*;
import ghidra.util.task.TaskMonitor;
import java.io.*;
import java.util.*;
import java.util.concurrent.*;

public class DecompAll implements GhidraLaunchable {
    public static void main(String[] a) throws Exception { new DecompAll().launch(new GhidraApplicationLayout(), a); }

    public void launch(GhidraApplicationLayout layout, String[] a) throws Exception {
        Application.initializeApplication(layout, new HeadlessGhidraApplicationConfiguration());
        GhidraProject p = GhidraProject.openProject(a[0], a[1]);
        Program prog = p.openProgram("/", a[2], false);
        int tx = prog.startTransaction("pdata");
        Memory m = prog.getMemory();
        MemoryBlock b = m.getBlock(".pdata");
        AddressSpace sp = prog.getAddressFactory().getDefaultAddressSpace();
        int made = 0;
        for (Address x = b.getStart(); x.compareTo(b.getEnd().subtract(7)) <= 0; x = x.add(8)) {
            long s = m.getInt(x) & 0xffffffffL;
            if (s == 0) continue;
            Address f = sp.getAddress(s);
            if (!m.contains(f) || prog.getFunctionManager().getFunctionAt(f) != null) continue;
            new DisassembleCommand(f, null, true).applyTo(prog, TaskMonitor.DUMMY);
            if (new CreateFunctionCmd(f).applyTo(prog, TaskMonitor.DUMMY)) made++;
        }
        prog.endTransaction(tx, true);
        p.save(prog);
        System.out.println("functions made from pdata: " + made);
        List<Function> fs = new ArrayList<>();
        for (Function f : prog.getFunctionManager().getFunctions(true)) fs.add(f);
        String[] out = new String[fs.size()];
        int nt = Integer.parseInt(a[4]);
        ExecutorService ex = Executors.newFixedThreadPool(nt);
        java.util.concurrent.atomic.AtomicInteger next = new java.util.concurrent.atomic.AtomicInteger();
        List<Future<?>> js = new ArrayList<>();
        for (int t = 0; t < nt; t++) js.add(ex.submit(() -> {
            DecompInterface d = new DecompInterface();
            d.openProgram(prog);
            int i;
            while ((i = next.getAndIncrement()) < out.length) {
                Function f = fs.get(i);
                DecompileResults r = d.decompileFunction(f, 15, TaskMonitor.DUMMY);
                out[i] = "//==== " + f.getEntryPoint() + " " + f.getName() + " size " + f.getBody().getNumAddresses() + "\n"
                    + (r.decompileCompleted() ? r.getDecompiledFunction().getC() : "// failed: " + r.getErrorMessage());
                if (i % 1000 == 0) System.out.println("at " + i + " / " + out.length);
            }
            d.dispose();
        }));
        for (Future<?> j : js) j.get();
        ex.shutdown();
        try (PrintWriter w = new PrintWriter(a[3], "UTF-8")) { for (String s : out) w.println(s); }
        System.out.println("done " + out.length);
        p.close();
        System.exit(0);
    }
}
