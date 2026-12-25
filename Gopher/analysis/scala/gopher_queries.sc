import io.shiftleft.codepropertygraph.generated.Cpg
import io.shiftleft.codepropertygraph.generated.nodes.{CfgNode, Method}
import io.shiftleft.semanticcpg.language.*
import java.nio.file.{Files, Paths}

object GopherQueries {
  private def isSourceMethod(method: Method): Boolean =
    !method.isExternal &&
      method.lineNumber.isDefined && method.lineNumberEnd.isDefined &&
      !Set("<module>", "<body>", "<clinit>", "<fakeNew>", "<metaClassCallHandler>")(method.name) &&
      !method.name.endsWith("<metaClassAdapter>")

  def withGraph[A](path: String)(query: Cpg => A): A = {
    val file = Paths.get(path)
    require(Files.isRegularFile(file) && Files.size(file) > 0, s"Missing CPG: $file")
    val cpg = Cpg.withStorage(file, false)
    try query(cpg)
    finally cpg.close()
  }

  def targetMethod(cpg: Cpg, filename: String, line: Int, name: String): Method = {
    val path = Paths.get(filename).toAbsolutePath.normalize().toString.replace('\\', '/')
    val concrete = cpg.method.filter(isSourceMethod).l
    val fileMethods = concrete.filter { method =>
      val file = method.filename.replace('\\', '/')
      file == path || (file.nonEmpty && path.endsWith("/" + file.stripPrefix("./")))
    }
    val available = if (fileMethods.nonEmpty) fileMethods else concrete.filter(_.filename.isEmpty)
    val located = available.filter(m => m.lineNumber.exists(_ <= line) && m.lineNumberEnd.exists(_ >= line))
    val named = located.filter(m => m.name == name || m.fullName == name)
    val candidates = if (named.nonEmpty) named else located
    candidates.minByOption(m => m.lineNumberEnd.get - m.lineNumber.get).getOrElse {
      throw new IllegalArgumentException(s"No concrete method contains $filename:$line")
    }
  }

  def sameScopeMethods(cpg: Cpg, target: Method): List[Method] =
    target.start.typeDecl.headOption.map { owner =>
      cpg.method.filter { method =>
        isSourceMethod(method) && method.start.typeDecl.exists(_.id == owner.id)
      }.l
    }.getOrElse(List(target))

  def cfgNodes(method: Method): List[CfgNode] =
    method.ast.collectAll[CfgNode].l

  def methodLines(method: Method): Seq[Int] =
    for {
      start <- method.lineNumber.toSeq
      end <- method.lineNumberEnd.toSeq
      line <- start to end
    } yield line

  def completeLines(filename: String, method: Method, hits: Set[Int], control: Boolean): Set[Int] = {
    val local = hits.intersect(methodLines(method).toSet)
    if (local.isEmpty || !filename.endsWith(".java")) return local

    import com.sun.source.tree.*
    import com.sun.source.util.{JavacTask, Trees, TreeScanner}
    import javax.tools.ToolProvider

    val compiler = ToolProvider.getSystemJavaCompiler
    require(compiler != null, "A full JDK is required to recover Java source ranges.")
    val files = compiler.getStandardFileManager(null, null, java.nio.charset.StandardCharsets.UTF_8)
    try {
      val task = compiler.getTask(null, files, null, java.util.List.of("-proc:none"), null,
        files.getJavaFileObjects(filename)).asInstanceOf[JavacTask]
      val unit = task.parse().iterator().next()
      val positions = Trees.instance(task).getSourcePositions
      val lines = scala.collection.mutable.Set.from(local)
      def line(offset: Long): Int = unit.getLineMap.getLineNumber(offset).toInt
      val start = method.lineNumber.get
      val stop = method.lineNumberEnd.get
      new TreeScanner[Unit, Unit] {
        override def scan(tree: Tree, p: Unit): Unit = {
          if (tree == null) return
          val begin = positions.getStartPosition(unit, tree)
          val end = positions.getEndPosition(unit, tree)
          if (begin >= 0 && end > begin) {
            val first = line(begin)
            val last = line(end - 1)
            if (first > stop || last < start) return
            if (first >= start && last <= stop) tree match {
              case m: MethodTree if !control && last == stop && m.getBody != null =>
                val body = positions.getStartPosition(unit, m.getBody)
                if (body >= 0 && (start to line(body)).exists(local)) {
                  lines ++= start to line(body)
                  lines += stop
                }
              case _: BlockTree if !control && lines(first) => lines += last
              case _: IfTree | _: ForLoopTree | _: EnhancedForLoopTree | _: WhileLoopTree |
                   _: DoWhileLoopTree | _: SwitchTree if control && local(first) =>
                lines ++= first to last
              case _: VariableTree | _: ExpressionStatementTree | _: ReturnTree | _: ThrowTree |
                   _: AssertTree | _: ParenthesizedTree if !control && local.exists(n => first <= n && n <= last) =>
                lines ++= first to last
              case _ =>
            }
          }
          super.scan(tree, p)
        }
      }.scan(unit, ())
      lines.toSet
    } finally files.close()
  }

  def printLines(lines: Iterable[Int]): Unit =
    println(lines.toSet.toList.sorted.mkString("[", ",", "]"))
}
