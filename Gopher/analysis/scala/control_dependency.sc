import io.shiftleft.codepropertygraph.generated.nodes.CfgNode
import io.shiftleft.semanticcpg.language.*
import scala.collection.mutable

@main def controlDependency(cpgFile: String, filename: String, lineNumber: Int, methodName: String = ""): Unit = {
  GopherQueries.withGraph(cpgFile) { cpg =>
    val method = GopherQueries.targetMethod(cpg, filename, lineNumber, methodName)
    val nodes = GopherQueries.cfgNodes(method)
    val local = nodes.map(_.id).toSet
    val seeds = nodes.filter(_.lineNumber.contains(lineNumber))
    if (seeds.isEmpty) {
      throw new IllegalArgumentException(s"No CFG node at $filename:$lineNumber")
    }
    val seen = mutable.Set.from(seeds.map(_.id))
    val pending = mutable.Queue.from(seeds)
    var hasControlContext = false
    while (pending.nonEmpty) {
      val current = pending.dequeue()
      val related: Iterator[CfgNode] =
        Iterator.single(current).controlledBy ++
        Iterator.single(current).controls ++
        Iterator.single(current).dominates ++
        Iterator.single(current).dominatedBy ++
        Iterator.single(current).postDominates ++
        Iterator.single(current).postDominatedBy
      related.filter(node => local(node.id)).foreach { node =>
        hasControlContext = true
        if (seen.add(node.id)) pending.enqueue(node)
      }
    }
    val lines = if (hasControlContext) GopherQueries.methodLines(method) else Seq(lineNumber)
    GopherQueries.printLines(lines)
  }
}
