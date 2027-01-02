import 'package:flutter/widgets.dart';

class Address {
  const Address({required this.path, required this.builder, this.routes = const []});

  final String path;
  final Widget Function(String part) builder;
  final List<Address> routes;
}

class Door extends Address {
  Door({required super.path, required Widget Function(String part) build}) : super(builder: build);
}

class Panel extends StatelessWidget {
  const Panel(this.title, {super.key});

  final String title;

  @override
  Widget build(BuildContext context) => Text(heading(title));
}

String heading(String text) {
  return text.toUpperCase();
}

abstract final class Words {
  static const plants = 'Plants';
  static const tools = 'Tools';
}

class ActionTile extends StatelessWidget {
  const ActionTile({super.key, required this.onPick});

  final VoidCallback onPick;

  @override
  Widget build(BuildContext context) => GestureDetector(onTap: onPick);
}

class PruneTile extends StatelessWidget {
  const PruneTile({super.key, required this.prune});

  final Future<void> Function() prune;

  @override
  Widget build(BuildContext context) => GestureDetector(onTap: () {
        if (prune case final run) run();
      });
}
