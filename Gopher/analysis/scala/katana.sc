import io.joern.dataflowengineoss.language.*
import io.shiftleft.semanticcpg.language.*
import scala.collection.mutable

@main def katana(cpgFile: String, filename: String, lineNumber: Int, methodName: String = ""): Unit = {
  GopherQueries.withGraph(cpgFile) { cpg =>
    val target = GopherQueries.targetMethod(cpg, filename, lineNumber, methodName)
    val nodes = GopherQueries.sameScopeMethods(cpg, target).flatMap(GopherQueries.cfgNodes)
    val local = nodes.iterator.map(_.id).toSet
    val seeds = GopherQueries.cfgNodes(target).filter(_.lineNumber.contains(lineNumber))
    require(seeds.nonEmpty, s"No CFG node at $filename:$lineNumber")
    val seen = mutable.Set.from(seeds.map(_.id))
    val pending = mutable.Queue.from(seeds)
    val lines = mutable.Set(lineNumber)
    while (pending.nonEmpty) {
      val current = pending.dequeue()
      val predecessors = Iterator.single(current).ddgIn ++ Iterator.single(current).controlledBy
      predecessors.filter(node => local(node.id) && seen.add(node.id)).foreach { node =>
        node.lineNumber.foreach(line => lines.add(line))
        pending.enqueue(node)
      }
    }
    GopherQueries.printLines(lines)
  }
}
