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

  def printLines(lines: Iterable[Int]): Unit =
    println(lines.toSet.toList.sorted.mkString("[", ",", "]"))
}
