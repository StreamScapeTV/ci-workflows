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

  /// A call that is given what it loads: its own name and what is given. Only the opening is named by the latter.
  final loads = <({Set<String> loader, Does given})>[];

  /// Variables whose value is what is loaded, by [_declared], with the place.
  final params = <String, String>{};
}

/// One control, or with [open] what runs when the screen opens.
class Act {
  Act(this.at, {this.control = '', this.open = false, this.site, this.unless});

  final String control, at;
  final bool open;

  /// The variable this act gives a value to: with [site] listed only where that variable is loaded, with [unless] only
  /// where it is not.
  final String? site, unless;
  final does = Does();

  /// Null for a value that nothing loads.
  Map<String, Object?>? json() {
    if (site != null && !_loaded.contains(site) || _loaded.contains(unless)) {
      return null;
    }
    final all = _all(does, open, at);
    return {
      'control': control,
      if (open) 'open': true,
      if (all.functions.isNotEmpty) 'functions': all.functions.toList()..sort(),
      if (all.unknown.isNotEmpty) 'unknown': all.unknown.toList()..sort(),
      if (all.navigation) 'navigation': true,
    };
  }
}

/// With everything the followed bodies do; one that was not read cannot be followed. [Does.params] of the result are
/// the variables that are named where they are given.
Does _all(Does start, bool open, String at) {
  final all = Does();
  final seen = <String>{};
  final waiting = <Does>[start];
  void follow(String key) {
    if (!seen.add(key)) return;
    if (bodies[key] case final body?) {
      waiting.add(body);
    } else {
      all.unknown.add(at);
    }
  }

  while (waiting.isNotEmpty) {
    final from = waiting.removeLast();
    all.functions.addAll(from.functions);
    all.unknown.addAll(from.unknown);
    all.navigation |= from.navigation;
    from.follow.forEach(follow);
    for (final load in from.loads) {
      if (open) {
        waiting.add(load.given);
      } else {
        all.functions.addAll(load.loader);
      }
    }
    for (final MapEntry(:key, value: place) in from.params.entries) {
      final value = '=$key';
      if (bodies.containsKey(value)) {
        follow(value);
      } else if (sites.containsKey(key)) {
        all.params[key] = place;
      } else {
        all.unknown.add(place);
      }
    }
  }
  return all;
}

/// The bodies that may be followed, by [_key]; with a leading `=` what a variable or method gives as its value.
final bodies = <String, Does>{};

/// Where a variable that says what to load is given a value, by [_declared].
final sites = <String, List<Act>>{};

/// The variables that are loaded when a screen opens, also through others.
final _loaded = <String>{};

/// From the openings back to where the loaded values are given; call once, after every file was read.
void findLoaded(Iterable<Act> acts) {
  final waiting = <String>[
    for (final act in acts)
      if (act.open && act.site == null) ..._all(act.does, true, act.at).params.keys,
  ];
  while (waiting.isNotEmpty) {
    final key = waiting.removeLast();
    if (!_loaded.add(key)) continue;
    for (final act in sites[key] ?? const <Act>[]) {
      waiting.addAll(_all(act.does, true, act.at).params.keys);
    }
  }
}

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

/// A function that loads: it answers a `Future` or a `Stream`.
bool _loadsBy(DartType type) =>
    type is FunctionType && (type.returnType.isDartAsyncFuture || type.returnType.isDartAsyncStream);

/// An object of the project that holds the function that loads: it says what a shared loader loads.
bool _isSource(DartType? type) {
  if (type is! InterfaceType || _path(type.element) == null || _isUi(type.element)) {
    return false;
  }
  return [type, ...type.allSupertypes].any((each) => each.element.fields
      .any((field) => !field.isStatic && _loadsBy(field.type)));
}

/// A variable by where it is declared: the same in every file that names it.
String _declared(Element element) {
  final base = element.baseElement;
  return '${_path(base)}:${base.firstFragment.nameOffset}';
}

/// What [value] gives, into [into]: the names of functions, statics and constructors of the project, variables that are
/// named where they get their value, or [at] as unknown.
void give(Expression value, Does into, String at) {
  void named(Element? element) {
    var found = element?.baseElement;
    var isStatic = false;
    if (found is PropertyAccessorElement) {
      isStatic = found.isStatic;
      // A getter somebody wrote has no variable of its own.
      if (found.isOriginDeclaration && !isStatic) {
        _isUi(found.enclosingElement) ? into.follow.add('=${_declared(found)}') : into.unknown.add(at);
        return;
      }
      if (!found.isOriginDeclaration) found = found.variable;
    }
    final owner = found?.enclosingElement;
    final file = found == null ? null : _path(found);
    if (found == null || file == null) {
      into.unknown.add(at);
    } else if (found is FieldElement && !found.isStatic || found is LocalVariableElement || found is FormalParameterElement) {
      into.params[_declared(found)] = at;
    } else if (owner is LibraryElement) {
      into.functions.add('$file#${found.name}');
    } else if (owner is InstanceElement && (isStatic || found is FieldElement)) {
      into.functions.add('$file#${owner.name}.${found.name}');
    } else {
      into.unknown.add(at);
    }
  }

  switch (value) {
    case NullLiteral():
      break;
    case ParenthesizedExpression(:final expression):
      give(expression, into, at);
    case PostfixExpression(:final operand) when value.operator.lexeme == '!':
      give(operand, into, at);
    case AsExpression(:final expression):
      give(expression, into, at);
    case ConditionalExpression(:final thenExpression, :final elseExpression):
      give(thenExpression, into, at);
      give(elseExpression, into, at);
    case BinaryExpression(:final leftOperand, :final rightOperand) when value.operator.lexeme == '??':
      give(leftOperand, into, at);
      give(rightOperand, into, at);
    case SwitchExpression(:final cases):
      for (final each in cases) {
        give(each.expression, into, at);
      }
    case SimpleIdentifier(:final element):
      named(element);
    case PrefixedIdentifier(:final identifier):
      named(identifier.element);
    case PropertyAccess(:final propertyName):
      named(propertyName.element);
    case InstanceCreationExpression(:final constructorName, :final argumentList):
      // A source made in place is named by what it loads with.
      final loads = Does();
      final unit = (value.root as CompilationUnit).declaredFragment!.source.fullName;
      for (final argument in argumentList.arguments) {
        if (_loadsBy(argument.correspondingParameter?.type ?? argument.argumentExpression.staticType!)) {
          Calls(loads, unit, at).value(argument.argumentExpression);
        }
      }
      if (loads.functions.isNotEmpty || loads.follow.isNotEmpty) {
        into.functions.addAll(loads.functions);
        into.follow.addAll(loads.follow);
        into.unknown.addAll(loads.unknown);
        return;
      }
      final made = constructorName.element?.baseElement;
      final of = made?.enclosingElement;
      final file = of == null ? null : _path(of);
      if (file == null) {
        into.unknown.add(at);
      } else {
        final name = constructorName.name?.name;
        into.functions.add(name == null ? '$file#${of!.name}' : '$file#${of!.name}.$name');
      }
    case MethodInvocation(:final methodName):
      final method = methodName.element?.baseElement;
      final owner = method?.enclosingElement;
      final file = method == null ? null : _path(method);
      if (method is! ExecutableElement || file == null) {
        into.unknown.add(at);
      } else if (_isUi(owner)) {
        // A widget's own helper: what it answers.
        into.follow.add('=${_declared(method)}');
      } else {
        final of = owner is InstanceElement ? '${owner.name}.' : '';
        into.functions.add('$file#$of${method.name}');
      }
    default:
      into.unknown.add(at);
  }
}

/// The variable an argument gives its value to: of a constructor the field of that name, else the parameter.
String? _takes(Argument argument) {
  final parameter = argument.correspondingParameter?.baseElement;
  if (parameter == null || _path(parameter) == null) return null;
  final type = argument.correspondingParameter!.type;
  if (!_isSource(type) && !_loadsBy(type)) return null;
  if (argument.parent?.parent case InstanceCreationExpression(:final staticType)) {
    if (staticType is InterfaceType) {
      for (final type in [staticType, ...staticType.allSupertypes]) {
        final field = type.element.getField(parameter.name ?? '');
        if (field != null) return _declared(field);
      }
    }
  }
  return _declared(parameter);
}

/// A value that nothing uses: a statement, a part of a cascade, or what a `void` callback answers.
bool _isThrown(Expression node) {
  final parent = node.parent;
  switch (parent) {
    case ExpressionStatement() || CascadeExpression():
      return true;
    case ParenthesizedExpression():
      return _isThrown(parent);
    case ConditionalExpression() when parent.condition != node:
      return _isThrown(parent);
    case ExpressionFunctionBody(parent: final MethodDeclaration method):
      return method.returnType?.type is VoidType;
    case ExpressionFunctionBody(parent: final FunctionExpression closure):
      return switch (closure.parent) {
        FunctionDeclaration(:final returnType) => returnType?.type is VoidType,
        VariableDeclaration(:final declaredFragment) => _answersNothing(declaredFragment?.element.type),
        _ => _answersNothing(_wanted(closure)),
      };
    default:
      return false;
  }
}

/// The type of the parameter that [node] is given to.
DartType? _wanted(Expression node) => switch (node.parent) {
      NamedArgument(:final correspondingParameter) => correspondingParameter?.type,
      ArgumentList() => node.correspondingParameter?.type,
      _ => null,
    };

bool _answersNothing(DartType? type) => type is FunctionType && type.returnType is VoidType;

/// A function that does something and answers nothing at once: no builder, formatter or check.
bool _isAction(DartType type) =>
    type is FunctionType &&
    (type.returnType is VoidType || type.returnType.isDartAsyncFuture);

/// A function given to a parameter named `on…`, or an action given to a widget or helper of the project under any name.
bool _isControl(Argument argument) {
  final parameter = argument.correspondingParameter;
  final named = _callbackName.hasMatch(parameter?.name ?? '');
  if (argument.argumentExpression.staticType is! FunctionType && !_isDynamic(argument)) {
    return false;
  }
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

/// A dynamic value where a callback is wanted: what it calls cannot be seen.
bool _isDynamic(Argument argument) {
  final parameter = argument.correspondingParameter;
  final wanted = parameter?.type;
  return argument.argumentExpression.staticType is DynamicType &&
      _callbackName.hasMatch(parameter?.name ?? '') &&
      (wanted is FunctionType || wanted is DynamicType || (wanted?.isDartCoreFunction ?? false));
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
    // `late final answer = load();` runs when a builder first reads it.
    if (element is FieldElement && element.hasInitializer && _isUi(element.enclosingElement) &&
        (element.type.isDartAsyncFuture || element.type.isDartAsyncStream)) {
      does.follow.add(_key(element, unit));
    }
    switch (element) {
      case ExecutableElement()
          when element is! ConstructorElement &&
              element is! PropertyAccessorElement:
        final parent = node.parent;
        if (parent is MethodInvocation && parent.methodName == node) {
          _call(element, arguments: parent.argumentList, thrown: _isThrown(parent));
        } else {
          // Torn off: thrown away is what a `void` callback gets from it.
          final whole = parent is PrefixedIdentifier && parent.identifier == node ||
                  parent is PropertyAccess && parent.propertyName == node
              ? parent! as Expression
              : node;
          _call(element, thrown: _answersNothing(_wanted(whole)));
        }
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
    // `source.load(reader)` on a method nobody wrote as one: the object says what is loaded.
    final object = node.methodName.element is MethodElement ? null : node.realTarget;
    _loading(object, node.argumentList, () => _name(node.methodName),
        () => super.visitMethodInvocation(node), [node.target, node.typeArguments]);
  }

  /// `widget.source.load()`, where `load` is a field that holds a function.
  @override
  void visitFunctionExpressionInvocation(FunctionExpressionInvocation node) {
    final (object, name) = switch (node.function) {
      PropertyAccess(:final realTarget, :final propertyName) => (realTarget, propertyName),
      PrefixedIdentifier(:final prefix, :final identifier) => (prefix, identifier),
      final SimpleIdentifier local => (null, local),
      _ => (null, null),
    };
    if (name == null) {
      super.visitFunctionExpressionInvocation(node);
      return;
    }
    _loading(object, node.argumentList, () => _name(name),
        () => super.visitFunctionExpressionInvocation(node), [object, node.typeArguments]);
  }

  /// What the called name stands for, without its arguments.
  Does _name(SimpleIdentifier name) {
    final called = Does();
    Calls(called, unit, at).visitSimpleIdentifier(name);
    return called;
  }

  /// A call that is given a source, as its [object] or an argument, loads: [called] is what it is named by else.
  void _loading(Expression? object, ArgumentList arguments, Does Function() called, void Function() plain,
      List<AstNode?> rest) {
    final given = Does();
    for (final value in [
      ?object,
      for (final argument in arguments.arguments) argument.argumentExpression,
    ]) {
      if (_isSource(value.staticType)) give(value, given, at);
    }
    if (given.functions.isEmpty && given.params.isEmpty && given.follow.isEmpty && given.unknown.isEmpty) {
      plain();
      return;
    }
    final loader = called();
    does.follow.addAll(loader.follow);
    does.navigation |= loader.navigation;
    does.unknown.addAll(loader.unknown);
    // A widget's own method is followed; what it loads is found inside it.
    if (loader.functions.isNotEmpty) {
      does.loads.add((loader: loader.functions, given: given));
    }
    for (final part in rest) {
      part?.accept(this);
    }
    arguments.accept(this);
  }

  void _call(ExecutableElement element, {ArgumentList? arguments, bool thrown = false}) {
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
      if (!_ofData.contains(element.name) &&
          (thrown || !_isValue(element.returnType))) {
        does.functions.add('$file#${owner.name}.${element.name}${_given(arguments)}');
      }
    } else if (thrown || !_isValue(element.returnType)) {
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
      // A function that loads, called when a screen opens, is followed to where it is given.
      if (_loadsBy(type)) {
        does.params[_declared(element)] = at;
        return;
      }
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

  /// What [element] gives as its value, for a shared loader that loads it.
  void _value(Element element, Expression value) {
    final at = '${relative(unit)}:${line(value.offset)}';
    give(value, bodies.putIfAbsent('=${_declared(element)}', Does.new), at);
  }

  @override
  void visitAssignmentExpression(AssignmentExpression node) {
    var written = node.writeElement?.baseElement;
    if (written is SetterElement && !written.isOriginDeclaration) written = written.variable;
    if ((written is FieldElement || written is LocalVariableElement) && _isSource(node.writeType)) {
      _value(written!, node.rightHandSide);
    }
    super.visitAssignmentExpression(node);
  }

  @override
  void visitMethodDeclaration(MethodDeclaration node) {
    final element = node.declaredFragment?.element;
    if (element != null && _isSource(element.returnType)) {
      final answers = Answers();
      node.body.accept(answers);
      for (final answer in answers.found) {
        _value(element, answer);
      }
    }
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
    if (element != null && initializer != null && _isSource(element.type)) {
      _value(element, initializer);
    }
    final runs = element is LocalVariableElement && element.type is FunctionType ||
        element is FieldElement &&
            _isUi(element.enclosingElement) &&
            (element.type.isDartAsyncFuture || element.type.isDartAsyncStream);
    if (element != null && initializer != null && runs) {
      final at = '${relative(unit)}:${line(node.offset)}';
      final does = bodies.putIfAbsent(_key(element, unit), Does.new);
      Calls(does, unit, at).value(initializer);
    }
    super.visitVariableDeclaration(node);
  }
}

/// What a body returns; a closure inside it returns for itself.
class Answers extends RecursiveAstVisitor<void> {
  final found = <Expression>[];

  @override
  void visitExpressionFunctionBody(ExpressionFunctionBody node) => found.add(node.expression);

  @override
  void visitReturnStatement(ReturnStatement node) {
    if (node.expression case final answer?) found.add(answer);
  }

  @override
  void visitFunctionExpression(FunctionExpression node) {}
}

/// The controls and the opening calls of one declaration, into [into].
class Acts extends RecursiveAstVisitor<void> {
  Acts(this.into, this.unit, this.line, {this.skip = const {}});

  final List<Act> into;
  final String unit;
  final int Function(int offset) line;
  final Set<AstNode> skip;

  Act _act(AstNode node, {String control = '', bool open = false, String? unless}) {
    final at = '${relative(unit)}:${line(node.offset)}';
    final act = Act(at, control: control, open: open, unless: unless);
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
      final taken = _takes(argument);
      if (taken != null) {
        final given = Act('${relative(unit)}:${line(argument.offset)}', open: true, site: taken);
        if (_isSource(argument.correspondingParameter!.type)) {
          give(argument.argumentExpression, given.does, given.at);
        } else {
          Calls(given.does, unit, given.at).value(argument.argumentExpression);
        }
        into.add(given);
        sites.putIfAbsent(taken, () => []).add(given);
      }
      final Act act;
      if (_isControl(argument)) {
        act = _act(argument, control: _controlName(node.parent), unless: taken);
      } else if ((widget == 'FutureBuilder' && name == 'future') ||
          (widget == 'StreamBuilder' && name == 'stream')) {
        act = _act(argument, open: true);
      } else {
        continue;
      }
      if (_isDynamic(argument)) act.does.unknown.add(act.at);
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
