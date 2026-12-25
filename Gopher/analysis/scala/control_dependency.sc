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
    val lines = mutable.Set.empty[Int]

    def include(guard: CfgNode): Unit = {
      guard.lineNumber.foreach(lines.add)
      guard.start.inAst.takeWhile(n => n.label != "BLOCK" && n.id != method.id)
        .isControlStructure.lineNumber.headOption.foreach(lines.add)
    }

    while (pending.nonEmpty) {
      val current = pending.dequeue()
      val parents = current.start.controlledBy.filter(n => local(n.id)).toList
      val guards = if (parents.nonEmpty) parents.iterator else {
        val post = current.start.postDominates.map(_.id).toSet + current.id
        current.start.dominatedBy.filter { n =>
          local(n.id) && !post(n.id) && n.start.cfgNext.exists(s => post(s.id))
        }
      }
      guards.foreach { guard =>
        if (seen.add(guard.id)) {
          pending.enqueue(guard)
          include(guard)
        }
      }
      val controlled = current.start.controls.filter(n => local(n.id)).toList
      if (controlled.nonEmpty) {
        val joins = current.start.postDominatedBy.map(_.id).toSet
        val region = current.start.dominates.map(_.id).toSet
        val branch = controlled.filter(n => region(n.id) && !joins(n.id))
        if (branch.nonEmpty) include(current)
        if (!filename.endsWith(".java")) branch.flatMap(_.lineNumber).foreach(lines.add)
      }
    }
    GopherQueries.printLines(GopherQueries.completeLines(filename, method, lines.toSet, control = true))
  }
}
