// read.dart REPOSITORY OUT: what the Dart code of a project declares, what each declaration uses, and which
// declarations open a route. Only the project's own packages (those inside REPOSITORY) are read.
import 'dart:convert';
import 'dart:io';

import 'package:analyzer/dart/analysis/analysis_context_collection.dart';
import 'package:analyzer/dart/analysis/results.dart';
import 'package:analyzer/dart/ast/ast.dart';
import 'package:analyzer/dart/ast/visitor.dart';
import 'package:analyzer/dart/element/element.dart';
import 'package:analyzer/dart/element/type.dart';

import 'acts.dart';

late final String root;

/// file#name -> lines, what it uses and what its controls call.
final nodes = <String, ({List<int> lines, Set<String> uses, List<Act> acts})>{};
final routes = <Map<String, Object?>>[];

String? relative(String path) =>
    path.startsWith('$root/') ? path.substring(root.length + 1) : null;

/// The `lib` folder of every package of the package configs that lies in the repository.
List<String> ownFolders() {
  final folders = <String>{};
  final configs = Directory(root)
      .listSync(recursive: true, followLinks: false)
      .whereType<File>()
      .where((file) => file.path.endsWith('/.dart_tool/package_config.json'));
  for (final config in configs) {
    final packages = (jsonDecode(config.readAsStringSync()) as Map)['packages'];
    for (final package in packages as List) {
      final uri = config.uri.resolve('${package['rootUri']}/');
      if (uri.scheme != 'file') continue;
      final folder = Directory.fromUri(uri.normalizePath()).path;
      final lib = Directory('${folder.replaceAll(RegExp(r'/+$'), '')}/lib');
      if (relative(lib.path) case final inside?
          when lib.existsSync() && !inside.split('/').any(_isCopy)) {
        folders.add(lib.path);
      }
    }
  }
  return folders.toList()..sort();
}

/// Hidden folders hold the SDK, caches and other checkouts, not the project.
bool _isCopy(String part) => part.startsWith('.');

/// The declaration [element] is: a top-level one, or a static member of a class on its own; another member is its
/// class. A parameter or a local variable is none.
String? idOf(Element? element) {
  var found = element?.baseElement;
  if (found is PropertyAccessorElement) found = found.variable;
  final outer = found?.enclosingElement;
  if (found == null) return null;
  if (outer is LibraryElement) return _id(found, _name(found));
  if (outer is! InstanceElement) return null;
  final isStatic = switch (found) {
    ExecutableElement(:final isStatic) => isStatic,
    FieldElement(:final isStatic, :final isEnumConstant) =>
      isStatic && !isEnumConstant,
    _ => false,
  };
  return isStatic && found is! ConstructorElement
      ? _id(found, '${_name(outer)}.${_name(found)}')
      : _id(outer, _name(outer));
}

String _name(Element element) =>
    element.name ??
    (element is ExtensionElement
        ? 'extension on ${element.extendedType.getDisplayString()}'
        : '?');

String? _id(Element element, String name) {
  final path = element.firstFragment.libraryFragment?.source.fullName;
  final file = path == null ? null : relative(path);
  return file == null ? null : '$file#$name';
}

/// Every element a piece of code names.
class Uses extends RecursiveAstVisitor<void> {
  Uses(this.into, {this.skip = const {}});

  final Set<String> into;
  final Set<AstNode> skip;

  void add(Element? element) {
    if (idOf(element) case final id?) into.add(id);
  }

  @override
  void visitMethodDeclaration(MethodDeclaration node) {
    if (!skip.contains(node)) super.visitMethodDeclaration(node);
  }

  @override
  void visitFieldDeclaration(FieldDeclaration node) {
    if (!skip.contains(node)) super.visitFieldDeclaration(node);
  }

  @override
  void visitComment(Comment node) {}

  @override
  void visitSimpleIdentifier(SimpleIdentifier node) {
    // `Texts.name` uses that one member, not the whole of `Texts`.
    final element = node.element;
    if (element is InterfaceElement && _namesStaticMember(node)) return;
    add(element);
  }

  bool _namesStaticMember(SimpleIdentifier node) {
    final member = switch (node.parent) {
      PrefixedIdentifier(:final prefix, :final identifier) when prefix == node =>
        identifier.element,
      MethodInvocation(:final target, :final methodName) when target == node =>
        methodName.element,
      PropertyAccess(:final target, :final propertyName) when target == node =>
        propertyName.element,
      _ => null,
    };
    return switch (member) {
      PropertyAccessorElement(:final isStatic) => isStatic,
      MethodElement(:final isStatic) => isStatic,
      _ => false,
    };
  }

  @override
  void visitNamedType(NamedType node) {
    add(node.element);
    super.visitNamedType(node);
  }

  @override
  void visitConstructorName(ConstructorName node) {
    add(node.element);
    super.visitConstructorName(node);
  }

  @override
  void visitAssignmentExpression(AssignmentExpression node) {
    add(node.writeElement);
    add(node.readElement);
    add(node.element);
    super.visitAssignmentExpression(node);
  }

  @override
  void visitPostfixExpression(PostfixExpression node) {
    add(node.writeElement);
    add(node.element);
    super.visitPostfixExpression(node);
  }

  @override
  void visitPrefixExpression(PrefixExpression node) {
    add(node.writeElement);
    add(node.element);
    super.visitPrefixExpression(node);
  }

  @override
  void visitBinaryExpression(BinaryExpression node) {
    add(node.element);
    super.visitBinaryExpression(node);
  }

  @override
  void visitIndexExpression(IndexExpression node) {
    add(node.element);
    super.visitIndexExpression(node);
  }
}

bool _isScreen(DartType? type) =>
    type is InterfaceType &&
    [type, ...type.allSupertypes].any(
      (each) => const {'Widget', 'Page'}.contains(each.element.name),
    );

String? constantString(Expression expression) {
  if (expression is StringLiteral) return expression.stringValue;
  var element = switch (expression) {
    SimpleIdentifier(:final element) => element,
    PrefixedIdentifier(:final identifier) => identifier.element,
    PropertyAccess(:final propertyName) => propertyName.element,
    _ => null,
  };
  if (element is PropertyAccessorElement) element = element.variable;
  return element is VariableElement
      ? element.computeConstantValue()?.toStringValue()
      : null;
}

/// A route declaration is any object made with a `path` and a builder of a screen: `GoRoute(path:,
/// builder:)`, a `build:`, or a class of the project's own with such a field.
({Expression? path, List<Expression> builders})? _route(AstNode node) {
  if (node is! InstanceCreationExpression) return null;
  Expression? path;
  final builders = <Expression>[];
  for (final argument in node.argumentList.arguments) {
    final value = argument.argumentExpression;
    final type = value.staticType;
    final name = argument.correspondingParameter?.name;
    if (type is FunctionType &&
        _isScreen(type.returnType) &&
        (name == 'build' || (name ?? '').toLowerCase().endsWith('builder'))) {
      builders.add(value);
    } else if (name == 'path' &&
        type != null &&
        type.isDartCoreString) {
      path = value;
    }
  }
  return builders.isEmpty ? null : (path: path, builders: builders);
}

class Routes extends RecursiveAstVisitor<void> {
  @override
  void visitInstanceCreationExpression(InstanceCreationExpression node) {
    final found = _route(node);
    // Without a path (a shell) it is only the wrapper of the routes inside it.
    if (found != null && found.path != null) {
      var path = constantString(found.path!);
      final uses = <String>{};
      for (final builder in found.builders) {
        builder.accept(Uses(uses));
      }
      for (var outer = node.parent; outer != null; outer = outer.parent) {
        final wrapper = _route(outer);
        if (wrapper == null) continue;
        for (final builder in wrapper.builders) {
          builder.accept(Uses(uses));
        }
        final above = wrapper.path == null ? null : constantString(wrapper.path!);
        if (path != null && !path.startsWith('/') && above != null) {
          path = '${above.replaceAll(RegExp(r'/$'), '')}/$path';
        }
      }
      // A path made at run time stays unknown: the screen list names its source.
      if (path != null) routes.add({'path': path, 'uses': uses.toList()});
    }
    super.visitInstanceCreationExpression(node);
  }
}

void declare(ResolvedUnitResult unit, Element? element, AstNode node,
    {Set<AstNode> skip = const {}, String? name, AstNode? read}) {
  final id = name == null ? idOf(element) : _id(element!, name);
  if (id == null) return;
  // From the first annotation or word: a changed doc comment touches nothing.
  var start = node.offset;
  if (node is AnnotatedNode) {
    start = node.metadata.isEmpty
        ? node.firstTokenAfterCommentAndMetadata.offset
        : node.metadata.first.offset;
  }
  final known = nodes[id];
  final uses = known?.uses ?? <String>{};
  (read ?? node).accept(Uses(uses, skip: skip));
  uses.remove(id);
  int line(int offset) => unit.lineInfo.getLocation(offset).lineNumber;
  // A getter and its setter share a name: one range over both.
  final lines = [line(start), line(node.end)];
  if (known != null) {
    if (known.lines[0] < lines[0]) lines[0] = known.lines[0];
    if (known.lines[1] > lines[1]) lines[1] = known.lines[1];
  }
  final acts = known?.acts ?? <Act>[];
  (read ?? node).accept(Acts(acts, unit.path, line, skip: skip));
  nodes[id] = (lines: lines, uses: uses, acts: acts);
}

/// The static methods and fields of a class, mixin, enum or extension.
class Statics extends RecursiveAstVisitor<void> {
  final methods = <MethodDeclaration>[];
  final fields = <FieldDeclaration>[];

  @override
  void visitMethodDeclaration(MethodDeclaration node) {
    if (node.isStatic) methods.add(node);
  }

  @override
  void visitFieldDeclaration(FieldDeclaration node) {
    if (node.isStatic) fields.add(node);
  }
}

void read(ResolvedUnitResult unit) {
  for (final declaration in unit.unit.declarations) {
    if (declaration is TopLevelVariableDeclaration) {
      final variables = declaration.variables.variables;
      for (final variable in variables) {
        declare(unit, variable.declaredFragment?.element,
            variables.length == 1 ? declaration : variable,
            read: declaration);
      }
      continue;
    }
    final statics = Statics();
    declaration.visitChildren(statics);
    final element = declaration.declaredFragment?.element;
    if (element == null) continue;
    declare(unit, element, declaration,
        name: _name(element),
        skip: {...statics.methods, ...statics.fields});
    for (final method in statics.methods) {
      declare(unit, method.declaredFragment?.element, method);
    }
    for (final field in statics.fields) {
      for (final variable in field.fields.variables) {
        declare(unit, variable.declaredFragment?.element,
            field.fields.variables.length == 1 ? field : variable,
            read: field);
      }
    }
  }
  unit.unit.accept(Routes());
  unit.unit.accept(
    Bodies(unit.path, (offset) => unit.lineInfo.getLocation(offset).lineNumber),
  );
}

Future<void> main(List<String> arguments) async {
  root = Directory(arguments[0]).resolveSymbolicLinksSync();
  final folders = ownFolders();
  if (folders.isEmpty) {
    stderr.writeln('no package config: run pub get first');
    exit(1);
  }
  final contexts = AnalysisContextCollection(includedPaths: folders);
  final done = <String>{};
  for (final context in contexts.contexts) {
    for (final file in context.contextRoot.analyzedFiles()) {
      if (!file.endsWith('.dart') || !done.add(file)) continue;
      final unit = await context.currentSession.getResolvedUnit(file);
      if (unit is ResolvedUnitResult) read(unit);
    }
  }
  findLoaded(nodes.values.expand((node) => node.acts));
  File(arguments[1]).writeAsStringSync(jsonEncode({
    'nodes': {
      for (final entry in nodes.entries)
        entry.key: {
          'lines': entry.value.lines,
          'uses': entry.value.uses.toList()..sort(),
          'acts': [for (final act in entry.value.acts) ?act.json()],
        },
    },
    'routes': routes,
  }));
}
