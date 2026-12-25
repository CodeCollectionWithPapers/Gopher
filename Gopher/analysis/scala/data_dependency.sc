import io.joern.dataflowengineoss.language.*
import io.joern.dataflowengineoss.queryengine.EngineContext
import io.shiftleft.codepropertygraph.generated.nodes.{AstNode, Call, Identifier, Method, MethodParameterIn, Return}
import io.shiftleft.semanticcpg.language.*
import scala.collection.mutable

@main def dataDependency(cpgFile: String, filename: String, lineNumber: Int, methodName: String = ""): Unit = {
  GopherQueries.withGraph(cpgFile) { cpg =>
    given EngineContext = EngineContext()
    val target = GopherQueries.targetMethod(cpg, filename, lineNumber, methodName)
    val methods = GopherQueries.sameScopeMethods(cpg, target)
    val methodsByName = methods.map(m => m.fullName -> m).toMap
    val methodsByLocalName = methods.groupBy(_.name)
    val nodesByMethod = methods.map(m => m -> GopherQueries.cfgNodes(m)).toMap
    val owners = nodesByMethod.iterator.flatMap { case (method, nodes) =>
      nodes.iterator.map(node => node.id -> method)
    }.toMap
    def carriesValue(node: AstNode): Boolean = node match {
      case id: Identifier => id.name != "this" && id.name != "self"
      case parameter: MethodParameterIn => parameter.name != "this" && parameter.name != "self"
      case _: Method => false
      case _ => true
    }
    val cfg = nodesByMethod.valuesIterator.flatten.filter(carriesValue).toList
    val start = nodesByMethod(target).filter(node => node.lineNumber.contains(lineNumber) && carriesValue(node))
    if (start.isEmpty) {
      throw new IllegalArgumentException(s"No CFG node at $filename:$lineNumber")
    }
    val selected = mutable.LinkedHashSet(target)
    val localLines = mutable.Set(lineNumber)
    val pending = mutable.Queue(start)

    def visit(method: Method): Unit = {
      if (selected.add(method)) {
        val boundary = nodesByMethod(method).collect {
          case node: MethodParameterIn if carriesValue(node) => node
          case node: Return => node
        }
        if (boundary.nonEmpty) pending.enqueue(boundary)
      }
    }

    while (pending.nonEmpty) {
      val seeds = pending.dequeue()
      val backward = seeds.iterator.reachableByFlows(cfg.iterator)
      val forward = cfg.iterator.reachableByFlows(seeds.iterator)
      val related = (backward ++ forward)
        .filter(flow => flow.elements.forall(node => owners.contains(node.id) && carriesValue(node)))
        .flatMap(_.elements)
        .toList ++ seeds
      related.distinct.foreach { node =>
        val owner = owners(node.id)
        if (owner.id == target.id) {
          if (node.label != "METHOD_RETURN" && node.label != "METHOD_PARAMETER_OUT" && node.label != "BLOCK")
            node.lineNumber.foreach(localLines.add)
        } else visit(owner)
        node match {
          case call: Call =>
            val callee = methodsByName.get(call.methodFullName).orElse {
              if (call.code.startsWith("self.") || call.code.startsWith("this.")) {
                methodsByLocalName.get(call.name).collect { case List(method) => method }
              } else None
            }
            callee.foreach(visit)
          case _ =>
        }
      }
    }

    val internal = GopherQueries.completeLines(filename, target, localLines.toSet, control = false)
    val external = selected.filterNot(_.id == target.id).flatMap(GopherQueries.methodLines)
    GopherQueries.printLines(internal ++ external)
  }
}
