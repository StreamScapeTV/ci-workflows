import 'package:flutter/widgets.dart';
import 'package:parts/parts.dart';

import 'data.dart';

class Badge extends StatelessWidget {
  const Badge({super.key});

  @override
  Widget build(BuildContext context) => const Text('new');
}

class PlantsPage extends StatelessWidget {
  const PlantsPage({super.key});

  @override
  Widget build(BuildContext context) =>
      const Column(children: [Panel(Words.plants), Badge()]);
}

/// The tools.
class ToolsPage extends StatelessWidget {
  const ToolsPage({super.key});

  @override
  Widget build(BuildContext context) => const Panel(Words.tools);
}

class ToolPage extends StatelessWidget {
  const ToolPage(this.tool, {super.key});

  final String tool;

  @override
  Widget build(BuildContext context) => Text(heading(tool));
}

class ListPage extends StatelessWidget {
  const ListPage(this.list, {super.key});

  final String list;

  @override
  Widget build(BuildContext context) => Text(entries[list] ?? '');
}
