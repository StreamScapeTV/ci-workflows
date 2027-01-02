import 'package:flutter/widgets.dart';
import 'package:parts/parts.dart';

class Store {
  void water() {}

  /// A callback handed on in a repository is no control.
  void careful() => retried(() => water());
  void retried(void Function() work) => work();
  void load() {}
  void sow(String seed) {}
  Future<void> prune() async {}
  String label(String seed) => seed;
}

abstract class Job {}

class Mow extends Job {}

class Jobs {
  Future<void> start(Job job) async {}

  static Job rake() => Mow();

  static Future<void> ask(BuildContext context) async {}
}

final jobs = Jobs();

class JobsPage extends StatelessWidget {
  const JobsPage({super.key});

  @override
  Widget build(BuildContext context) => Column(children: [
        GestureDetector(key: const ValueKey('mow'), onTap: () => jobs.start(Mow())),
        GestureDetector(key: const ValueKey('rake'), onTap: () => jobs.start(Jobs.rake())),
        GestureDetector(key: const ValueKey('ask'), onTap: () => Jobs.ask(context)),
      ]);
}

class GardenNavigator extends InheritedWidget {
  const GardenNavigator({super.key, required this.open, required super.child});

  final void Function(String path) open;

  static GardenNavigator of(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<GardenNavigator>()!;

  @override
  bool updateShouldNotify(GardenNavigator old) => false;
}

final store = Store();

class WaterPage extends StatelessWidget {
  const WaterPage({super.key});

  @override
  Widget build(BuildContext context) =>
      GestureDetector(key: const ValueKey('water'), onTap: store.water);
}

class BedsPage extends StatefulWidget {
  const BedsPage({super.key, required this.hook});

  final dynamic hook;

  @override
  State<BedsPage> createState() => _BedsPageState();
}

class _BedsPageState extends State<BedsPage> {
  var _open = false;

  @override
  void initState() {
    super.initState();
    store.load();
  }

  void _water() {
    setState(() => _open = true);
    store.water();
  }

  @override
  Widget build(BuildContext context) => Column(children: [
        ActionTile(key: const ValueKey('sow'), onPick: () => store.sow('pea')),
        GestureDetector(key: const ValueKey('again'), onTap: _open ? null : _water),
        GestureDetector(key: const ValueKey('fold'), onTap: () => setState(() => _open = false)),
        GestureDetector(key: const ValueKey('hook'), onTap: () => widget.hook.run()),
      ]);
}

class MenuPage extends StatelessWidget {
  const MenuPage({super.key});

  void _go(BuildContext context) => Navigator.of(context).pushNamed('/water');

  @override
  Widget build(BuildContext context) {
    final leave = store.label('x').isEmpty
        ? null
        : () => GardenNavigator.of(context).open(store.label('/beds'));
    return Column(children: [
      GestureDetector(key: const ValueKey('go'), onTap: () => _go(context)),
      GestureDetector(key: const ValueKey('leave'), onTap: leave),
      PruneTile(key: const ValueKey('prune'), prune: store.prune),
      if (store.prune case final again) GestureDetector(key: const ValueKey('again'), onTap: () => again()),
      switch (store.prune) {
        final last => GestureDetector(key: const ValueKey('last'), onTap: () => last()),
      },
    ]);
  }
}
