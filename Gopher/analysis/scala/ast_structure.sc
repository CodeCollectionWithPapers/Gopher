import io.shiftleft.codepropertygraph.generated.nodes.{Call, FieldIdentifier, Identifier, Local, Method, MethodParameterIn, MethodReturn, TypeRef}
import io.shiftleft.semanticcpg.language.*
import java.nio.charset.StandardCharsets
import java.nio.file.{Files, Paths}
import scala.jdk.CollectionConverters.*

def methodSource(method: Method, lines: Vector[String]): String = {
  val first = method.lineNumber.get - 1
  val last = method.lineNumberEnd.get - 1
  val startColumn = method.columnNumber.getOrElse(1) - 1
  val endColumn = method.columnNumberEnd.getOrElse(lines(last).length)
  if (first == last) lines(first).take(endColumn).drop(startColumn)
  else {
    (Vector(lines(first).drop(startColumn)) ++ lines.slice(first + 1, last) :+
      lines(last).take(endColumn)).mkString("\n")
  }
}

def precedingDoc(lines: Vector[String], declarationLine: Int): List[String] = {
  val previous = lines.take(declarationLine - 1).reverse.dropWhile(_.trim.isEmpty)
  if (previous.headOption.exists(_.trim.endsWith("*/"))) {
    val tail = previous.takeWhile(line => !line.trim.startsWith("/*"))
    previous.lift(tail.size).filter(_.trim.startsWith("/**"))
      .map(line => (tail :+ line).reverse.map(_.trim).toList).getOrElse(Nil)
  } else Nil
}

@main def astStructure(
    cpgFile: String,
    filename: String,
    lineNumber: Int,
    methodName: String = "",
    focusedLines: String = "",
    unfiltered: Boolean = false
): Unit = {
  GopherQueries.withGraph(cpgFile) { cpg =>
    val target = GopherQueries.targetMethod(cpg, filename, lineNumber, methodName)
    val sourceLines = Files.readAllLines(Paths.get(filename), StandardCharsets.UTF_8).asScala.toVector
    val focus = focusedLines.split(",").flatMap(_.trim.toIntOption).toSet + lineNumber
    val javaSource = filename.toLowerCase(java.util.Locale.ROOT).endsWith(".java")
    val pythonSource = filename.toLowerCase(java.util.Locale.ROOT).endsWith(".py")
    val enclosing = target.start.typeDecl.headOption
    val context = enclosing.flatMap { owner =>
      val declaration = if (owner.code.nonEmpty && !owner.code.trim.startsWith("<")) {
        Some(owner.code.trim)
      } else if (pythonSource) {
        owner.lineNumber.flatMap(line => sourceLines.lift(line - 1)).map(_.trim).filter(_.startsWith("class "))
      } else None
      declaration.map(text => owner -> text)
    }.map { case (owner, declaration) =>
      val methods = GopherQueries.sameScopeMethods(cpg, target)
      val focusMethods = methods.filter(m => m.id == target.id || GopherQueries.methodLines(m).exists(focus))
      val focusAst = focusMethods.flatMap(_.ast.l).filter(_.lineNumber.exists(focus))
      val usedFields = focusAst.collect { case field: FieldIdentifier => field.canonicalName }.toSet
      val qualifiedReferences = focusAst.flatMap {
        case call: Call => List(call.methodFullName, call.typeFullName)
        case id: Identifier => List(id.typeFullName)
        case local: Local => List(local.typeFullName)
        case parameter: MethodParameterIn => List(parameter.typeFullName)
        case returned: MethodReturn => List(returned.typeFullName)
        case ref: TypeRef => List(ref.typeFullName)
        case _ => Nil
      }
      val words = "[A-Za-z_$][A-Za-z0-9_$]*".r
        .findAllIn(focus.toSeq.sorted.flatMap(line => sourceLines.lift(line - 1)).mkString("\n")).toSet
      val imports = cpg.imports.filter { node =>
        unfiltered || node.importedEntity.exists { entity =>
          if (entity.endsWith(".*")) {
            val prefix = entity.dropRight(1)
            qualifiedReferences.exists(_.startsWith(prefix))
          } else words(entity.split("\\.").last)
        }
      }.map { node =>
        val code = node.code.trim
        if (javaSource && !code.endsWith(";")) code + ";" else code
      }.l.distinct.sortBy(code => sourceLines.indexWhere(_.trim.startsWith(code.stripSuffix(";"))))
      val methodNames = methods.map(_.name).toSet
      val fields = owner.start.member.filter { member =>
        (unfiltered || usedFields(member.name)) && member.lineNumber.isDefined && !(pythonSource && methodNames(member.name))
      }.map { member =>
        val line = member.lineNumber.get
        val declaration = sourceLines.lift(line - 1).map(_.trim).filter { text =>
          text.endsWith(";") && text.count(_ == ';') == 1 && !text.contains('{') && !text.contains('}')
        }.getOrElse {
          if (javaSource) member.code.stripSuffix(";") + ";" else member.code
        }
        line -> List(declaration)
      }.l
      val retainedMethods = methods.filterNot(m => !unfiltered && focusMethods.contains(m)).flatMap { method =>
        method.lineNumber.map { line =>
          val summary = if (pythonSource) {
            val source = sourceLines.slice(line - 1, method.lineNumberEnd.get).map(_.trim)
            val colon = source.indexWhere(_.endsWith(":"))
            val header = if (colon >= 0) source.take(colon + 1).mkString(" ") else source.head
            val body = source.drop(colon + 1).dropWhile(text => text.isEmpty || text.startsWith("#"))
            val opening = "(?i)^[ru]{0,2}(\"{3}|'{3}|\"|')".r
            val doc = if (colon >= 0) body.headOption.flatMap(opening.findFirstMatchIn).toList.flatMap { matched =>
              val delimiter = matched.group(1)
              if (body.head.drop(matched.end).contains(delimiter)) List(body.head)
              else {
                val end = body.tail.indexWhere(_.contains(delimiter))
                if (end >= 0) body.take(end + 2).toList else Nil
              }
            } else Nil
            List(header.stripSuffix(":") + ":") ++ doc.map("    " + _) ++
              List("    # ... implementation redacted")
          } else {
            precedingDoc(sourceLines, line) ++
              List(method.code.trim.stripSuffix("{").trim + " {", "    // ... implementation redacted", "}")
          }
          line -> summary
        }
      }
      val body = (fields ++ retainedMethods).sortBy(_._1).flatMap(_._2).map("    " + _)
      val skeleton = if (pythonSource) {
        declaration.stripSuffix(":") + ":" :: body
      } else {
        declaration.stripSuffix("{").trim + " {" :: body ::: List("}")
      }
      (imports ++ skeleton).mkString("\n")
    }.getOrElse("")

    println(ujson.write(ujson.Obj(
      "method" -> ujson.Obj(
        "name" -> target.name,
        "startLine" -> target.lineNumber.get,
        "endLine" -> target.lineNumberEnd.get,
        "code" -> methodSource(target, sourceLines)
      ),
      "classStart" -> enclosing.flatMap(_.lineNumber).getOrElse(1),
      "context" -> context
    )))
  }
}
