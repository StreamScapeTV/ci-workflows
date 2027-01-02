// What the controls of a widget and the opening of a screen call (Agent State NS-59.7): from a callback through the
// widgets' own methods to the first function outside them.
import 'package:analyzer/dart/ast/ast.dart';
import 'package:analyzer/dart/ast/visitor.dart';
import 'package:analyzer/dart/element/element.dart';
import 'package:analyzer/dart/element/type.dart';

import 'read.dart' show constantString, relative;

/// What one body calls; [follow] names other bodies of widgets that it calls.
class Does {
  final functions = <String>{};
  final unknown = <String>{};
  final follow = <String>{};
  bool navigation = false;
}

/// One control, or with [open] what runs when the screen opens.
class Act {
  Act(this.at, {this.control = '', this.open = false});

  final String control, at;
  final bool open;
  final does = Does();

  /// With everything the followed bodies do; one that was not read cannot be followed.
  Map<String, Object?> json() {
    final all = Does();
    final seen = <String>{};
    final waiting = <Does>[does];
    while (waiting.isNotEmpty) {
      final from = waiting.removeLast();
      all.functions.addAll(from.functions);
      all.unknown.addAll(from.unknown);
      all.navigation |= from.navigation;
      for (final key in from.follow) {
        if (!seen.add(key)) continue;
        if (bodies[key] case final body?) {
          waiting.add(body);
        } else {
          all.unknown.add(at);
        }
      }
    }
    return {
      'control': control,
      if (open) 'open': true,
      if (all.functions.isNotEmpty) 'functions': all.functions.toList()..sort(),
      if (all.unknown.isNotEmpty) 'unknown': all.unknown.toList()..sort(),
      if (all.navigation) 'navigation': true,
    };
  }
}

/// The bodies that may be followed, by [_key].
final bodies = <String, Does>{};

const _opening = {'initState', 'didChangeDependencies'};

/// Of the framework or a package: what shows another screen or closes this one.
const _navigators = {'Navigator', 'NavigatorState', 'GoRouter', 'GoRouterHelper'};
const _sheets = {
  'showBottomSheet',
  'showCupertinoDialog',
  'showCupertinoModalPopup',
  'showDatePicker',
  'showDialog',
  'showGeneralDialog',
  'showMenu',
  'showModalBottomSheet',
  'showTimePicker',
};

/// Methods of data classes, no function of the app.
const _ofData = {'copyWith', 'dispose', 'toJson', 'toString'};

final _callbackName = RegExp(r'^on[A-Z]');

String? _path(Element element) {
  final path = element.firstFragment.libraryFragment?.source.fullName;
  return path == null ? null : relative(path);
}

bool _isUi(Element? owner) {
  bool ui(InterfaceElement element) => [element.thisType, ...element.allSupertypes]
      .any((each) => const {'Widget', 'State'}.contains(each.element.name));
  return switch (owner) {
    InterfaceElement() => ui(owner),
    ExtensionElement(extendedType: InterfaceType(:final element)) =>
      element.name == 'BuildContext' || ui(element),
    _ => false,
  };
}

bool _isLocal(Element element) =>
    element.enclosingElement is! LibraryElement &&
    element.enclosingElement is! InstanceElement;

/// [unit] tells the locals of different files apart.
String _key(Element element, String unit) {
  final base = element.baseElement;
  final file = _isLocal(base) ? relative(unit) : _path(base);
  return '$file:${base.firstFragment.nameOffset}';
}

/// A function that does something and answers nothing at once: no builder, formatter or check.
bool _isAction(DartType type) =>
    type is FunctionType &&
    (type.returnType is VoidType || type.returnType.isDartAsyncFuture);

/// A function given to a parameter named `on…`, or an action given to a widget or helper of the project under any name.
bool _isControl(Argument argument) {
  final parameter = argument.correspondingParameter;
  if (argument.argumentExpression.staticType is! FunctionType) return false;
  final named = _callbackName.hasMatch(parameter?.name ?? '');
  switch (argument.parent?.parent) {
    case InstanceCreationExpression(:final constructorName):
      final of = constructorName.element?.enclosingElement;
      return named ||
          (of != null &&
              _path(of) != null &&
              _isUi(of) &&
              _isAction(parameter!.type));
    case MethodInvocation(:final methodName):
      final method = methodName.element;
      if (method == null || _path(method) == null) return false;
      if (!_inUi(argument)) return false;
      // Inside another control the call is a part of what that one does.
      return (named || _isAction(parameter!.type)) &&
          !_insideControl(argument.parent!.parent!);
    default:
      return false;
  }
}

/// In a repository or service a callback is no control: only a widget's code, or a top-level function, has them.
bool _inUi(AstNode node) {
  final within = node.thisOrAncestorOfType<ClassDeclaration>();
  return within == null || _isUi(within.declaredFragment?.element);
}

bool _insideControl(AstNode node) {
  for (var outer = node.parent; outer != null; outer = outer.parent) {
    if (outer is Argument && _isControl(outer as Argument)) return true;
  }
  return false;
}

/// `(Name)` of what a method is given to do: a subclass, or a static factory, of an abstract class of the project. Many
/// functions of an app can go through one method.
String _given(ArgumentList? arguments) {
  for (final argument in arguments?.arguments ?? const <Argument>[]) {
    final wanted = argument.correspondingParameter?.type.element;
    if (wanted is! ClassElement || !wanted.isAbstract || _path(wanted) == null) {
      continue;
    }
    switch (argument.argumentExpression) {
      case InstanceCreationExpression(:final staticType?):
        final made = staticType.element;
        if (made != null && made != wanted && _path(made) != null) {
          return '(${made.name})';
        }
      case MethodInvocation(:final methodName):
        if (methodName.element case final MethodElement factory
            when factory.isStatic && _path(factory) != null) {
          return '(${factory.enclosingElement?.name}.${factory.name})';
        }
    }
  }
  return '';
}

bool _isNavigator(InstanceElement owner) {
  final name = owner.name ?? '';
  return const ['Navigation', 'Navigator', 'Router'].any(name.endsWith);
}

/// What answers at once with a value reads or formats; it is nothing the app does.
bool _isValue(DartType type) =>
    type is! VoidType &&
    type is! DynamicType &&
    !type.isDartAsyncFuture &&
    !type.isDartAsyncFutureOr &&
    !type.isDartAsyncStream;

/// What a piece of code calls, into [does].
class Calls extends RecursiveAstVisitor<void> {
  Calls(this.does, this.unit, this.at);

  final Does does;
  final String unit, at;

  /// What is given to a callback: of a choice only the two sides, not its condition.
  void value(Expression expression) {
    if (expression is ConditionalExpression) {
      value(expression.thenExpression);
      value(expression.elseExpression);
    } else {
      expression.accept(this);
    }
  }

  @override
  void visitComment(Comment node) {}

  @override
  void visitArgumentList(ArgumentList node) {
    // A callback of a widget built in here is a control of its own.
    for (final argument in node.arguments) {
      if (node.parent is! InstanceCreationExpression || !_isControl(argument)) {
        argument.accept(this);
      }
    }
  }

  @override
  void visitSimpleIdentifier(SimpleIdentifier node) {
    if (node.inDeclarationContext()) return;
    var element = node.element?.baseElement;
    if (element is GetterElement) element = element.variable;
    switch (element) {
      case ExecutableElement()
          when element is! ConstructorElement &&
              element is! PropertyAccessorElement:
        final parent = node.parent;
        _call(element, parent is MethodInvocation && parent.methodName == node ? parent.argumentList : null);
      case VariableElement(type: FunctionType()):
        _stored(element);
    }
  }

  @override
  void visitAssignmentExpression(AssignmentExpression node) {
    // A setter somebody wrote; a plain field is only a value.
    if (node.writeElement?.baseElement case final SetterElement setter
        when setter.isOriginDeclaration) {
      _call(setter);
    }
    super.visitAssignmentExpression(node);
  }

  @override
  void visitMethodInvocation(MethodInvocation node) {
    if (node.methodName.element == null &&
        node.realTarget?.staticType is DynamicType) {
      does.unknown.add(at);
    }
    super.visitMethodInvocation(node);
  }

  void _call(ExecutableElement element, [ArgumentList? arguments]) {
    if (_isLocal(element)) {
      does.follow.add(_key(element, unit));
      return;
    }
    final owner = element.enclosingElement;
    final file = _path(element);
    if (file != null && owner is InstanceElement && _isNavigator(owner)) {
      does.navigation = true;
    } else if (file == null) {
      if (_navigators.contains(owner?.name) || _sheets.contains(element.name)) {
        does.navigation = true;
      }
    } else if (_isUi(owner) ||
        element.formalParameters.any(
          (each) => each.type.element?.name == 'BuildContext',
        )) {
      // A widget's own method, or a helper that shows something.
      does.follow.add(_key(element, unit));
    } else if (owner is InstanceElement) {
      if (owner is! ExtensionElement &&
          !_ofData.contains(element.name) &&
          !_isValue(element.returnType)) {
        does.functions.add('$file#${owner.name}.${element.name}${_given(arguments)}');
      }
    } else if (!_isValue(element.returnType)) {
      does.functions.add('$file#${element.name}');
    }
  }

  /// A function held in a variable.
  void _stored(VariableElement element) {
    final owner = element.enclosingElement;
    final name = element.name ?? '';
    if (element is FieldElement &&
        owner is InstanceElement &&
        _path(element) != null &&
        _isNavigator(owner)) {
      does.navigation = true;
    } else if (_callbackName.hasMatch(name)) {
      // Followed where it is given.
    } else if (element is FormalParameterElement ||
        (element is FieldElement && _isUi(owner))) {
      // One that answers a value is nothing the app does. An action is followed where it is given, but a closure's
      // own parameter is given by nobody.
      final type = element.type as FunctionType;
      if (_isValue(type.returnType)) return;
      if (!_isAction(type) || owner?.name == null) does.unknown.add(at);
    } else if (element is LocalVariableElement) {
      does.follow.add(_key(element, unit));
    } else if (_path(element) case final file?
        when !_isValue((element.type as FunctionType).returnType)) {
      final of = owner is InstanceElement ? '${owner.name}.' : '';
      does.functions.add('$file#$of$name');
    }
  }
}

/// The bodies of a file that a callback may lead to.
class Bodies extends RecursiveAstVisitor<void> {
  Bodies(this.unit, this.line);

  final String unit;
  final int Function(int offset) line;

  void _take(Element? element, AstNode? body) {
    if (element == null || body == null || body is EmptyFunctionBody) return;
    final at = '${relative(unit)}:${line(body.offset)}';
    body.accept(
      Calls(bodies.putIfAbsent(_key(element, unit), Does.new), unit, at),
    );
  }

  @override
  void visitMethodDeclaration(MethodDeclaration node) {
    _take(node.declaredFragment?.element, node.body);
    super.visitMethodDeclaration(node);
  }

  @override
  void visitFunctionDeclaration(FunctionDeclaration node) {
    _take(node.declaredFragment?.element, node.functionExpression.body);
    super.visitFunctionDeclaration(node);
  }

  /// `case final run?`, in an `if` or a `switch`: calling `run` calls what was matched.
  void _bind(DartPattern? pattern, Expression matched) {
    if (pattern is NullCheckPattern) pattern = pattern.pattern;
    if (pattern is! DeclaredVariablePattern) return;
    final element = pattern.declaredFragment?.element;
    if (element != null && element.type is FunctionType) {
      final at = '${relative(unit)}:${line(pattern.offset)}';
      final does = bodies.putIfAbsent(_key(element, unit), Does.new);
      Calls(does, unit, at).value(matched);
    }
  }

  @override
  void visitIfStatement(IfStatement node) {
    _bind(node.caseClause?.guardedPattern.pattern, node.expression);
    super.visitIfStatement(node);
  }

  @override
  void visitIfElement(IfElement node) {
    _bind(node.caseClause?.guardedPattern.pattern, node.expression);
    super.visitIfElement(node);
  }

  @override
  void visitSwitchExpression(SwitchExpression node) {
    for (final each in node.cases) {
      _bind(each.guardedPattern.pattern, node.expression);
    }
    super.visitSwitchExpression(node);
  }

  @override
  void visitSwitchStatement(SwitchStatement node) {
    for (final each in node.members) {
      if (each is SwitchPatternCase) {
        _bind(each.guardedPattern.pattern, node.expression);
      }
    }
    super.visitSwitchStatement(node);
  }

  @override
  void visitVariableDeclaration(VariableDeclaration node) {
    final element = node.declaredFragment?.element;
    final initializer = node.initializer;
    if (element != null &&
        initializer != null &&
        element is LocalVariableElement &&
        element.type is FunctionType) {
      final at = '${relative(unit)}:${line(node.offset)}';
      final does = bodies.putIfAbsent(_key(element, unit), Does.new);
      Calls(does, unit, at).value(initializer);
    }
    super.visitVariableDeclaration(node);
  }
}

/// The controls and the opening calls of one declaration, into [into].
class Acts extends RecursiveAstVisitor<void> {
  Acts(this.into, this.unit, this.line, {this.skip = const {}});

  final List<Act> into;
  final String unit;
  final int Function(int offset) line;
  final Set<AstNode> skip;

  Act _act(AstNode node, {String control = '', bool open = false}) {
    final at = '${relative(unit)}:${line(node.offset)}';
    final act = Act(at, control: control, open: open);
    into.add(act);
    return act;
  }

  @override
  void visitMethodDeclaration(MethodDeclaration node) {
    if (skip.contains(node)) return;
    if (_opening.contains(node.name.lexeme) &&
        _isUi(node.declaredFragment?.element.enclosingElement)) {
      final act = _act(node, open: true);
      node.body.accept(Calls(act.does, unit, act.at));
    }
    super.visitMethodDeclaration(node);
  }

  @override
  void visitFieldDeclaration(FieldDeclaration node) {
    if (!skip.contains(node)) super.visitFieldDeclaration(node);
  }

  @override
  void visitArgumentList(ArgumentList node) {
    final widget = switch (node.parent) {
      InstanceCreationExpression(:final staticType) => staticType?.element?.name,
      _ => null,
    };
    for (final argument in node.arguments) {
      final name = argument.correspondingParameter?.name;
      final Act act;
      if (_isControl(argument)) {
        act = _act(argument, control: _controlName(node.parent));
      } else if ((widget == 'FutureBuilder' && name == 'future') ||
          (widget == 'StreamBuilder' && name == 'stream')) {
        act = _act(argument, open: true);
      } else {
        continue;
      }
      Calls(act.does, unit, act.at).value(argument.argumentExpression);
    }
    super.visitArgumentList(node);
  }
}

/// The name the scan knows a control by (NS-55.12): the semantics identifier, else the test key, of the widget itself
/// or of one around it alone. A part made at run time is `*`.
String _controlName(AstNode? node) {
  String? identifier, key;
  while (node != null) {
    final list = switch (node) {
      InstanceCreationExpression(:final argumentList) => argumentList,
      MethodInvocation(:final argumentList) => argumentList,
      _ => null,
    };
    if (list == null) break;
    for (final argument in list.arguments) {
      final value = argument.argumentExpression;
      switch (argument.correspondingParameter?.name) {
        case 'identifier':
          identifier ??= _text(value);
        case 'key':
          if (value
              case InstanceCreationExpression(
                :final argumentList,
                :final staticType,
              ) when const {'Key', 'ValueKey'}.contains(staticType?.element?.name)) {
            key ??= _text(argumentList.arguments.first.argumentExpression);
          }
      }
    }
    final around = node.parent;
    node = around is NamedArgument && around.name.lexeme == 'child'
        ? around.parent?.parent
        : null;
  }
  return identifier ?? key ?? '';
}

String? _text(Expression value) => value is StringInterpolation
    ? value.elements
          .map((each) => each is InterpolationString ? each.value : '*')
          .join()
    : constantString(value);
