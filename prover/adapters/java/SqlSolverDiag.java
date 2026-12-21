// 只用于给 SQLSolver 的 UNKNOWN 归因：打开 LogicSupport.dumpLiaFormulas（SQLSolver 自带的调试开关，
// 打开后会把解析失败、异常堆栈打印出来），然后照常调用 sqlsolver.api.Entry。不改变判定逻辑。
// 用 Java 的单文件源码模式运行：java -cp sqlsolver.jar SqlSolverDiag.java <Entry 的参数>
public class SqlSolverDiag {
  public static void main(String[] args) throws Exception {
    sqlsolver.superopt.logic.LogicSupport.setDumpLiaFormulas(true);
    sqlsolver.api.Entry.main(args);
  }
}
