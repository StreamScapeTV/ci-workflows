import 'package:flutter/widgets.dart';

class Source {
  const Source(this.load);

  final Future<void> Function() load;
}

final orderList = Source(() async {});

Source orderDetail(String id) => Source(() async {});

abstract final class Sources {
  static final tags = Source(() async {});
}

class Feed {
  Stream<int> watch(Source source) => const Stream.empty();
  Future<void> pull() async {}
}

final feed = Feed();

/// A shared widget: it loads what it is given when it opens.
class Shelf extends StatefulWidget {
  const Shelf({super.key, required this.source});

  final Source source;

  @override
  State<Shelf> createState() => _ShelfState();
}

class _ShelfState extends State<Shelf> {
  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    _watch();
  }

  void _watch() => feed.watch(widget.source).listen((_) {});

  @override
  Widget build(BuildContext context) => const SizedBox();
}

/// A shared widget around the other one: what it is given is passed on.
class Framed extends StatelessWidget {
  const Framed({super.key, required this.source});

  final Source source;

  @override
  Widget build(BuildContext context) => Shelf(source: source);
}

/// It loads by what it is given, into a field that is first read by the builder.
class Asked extends StatefulWidget {
  const Asked({super.key, required this.source});

  final Source source;

  @override
  State<Asked> createState() => _AskedState();
}

class _AskedState extends State<Asked> {
  late final _answer = widget.source.load();

  @override
  Widget build(BuildContext context) =>
      FutureBuilder(future: _answer, builder: (context, _) => const SizedBox());
}

class OrdersPage extends StatelessWidget {
  const OrdersPage({super.key});

  @override
  Widget build(BuildContext context) => Shelf(source: orderList);
}

class OrderPage extends StatelessWidget {
  const OrderPage(this.id, {super.key});

  final String id;

  @override
  Widget build(BuildContext context) => Shelf(source: orderDetail(id));
}

class RecentPage extends StatefulWidget {
  const RecentPage({super.key});

  @override
  State<RecentPage> createState() => _RecentPageState();
}

class _RecentPageState extends State<RecentPage> {
  late final _own = orderList;

  Widget _row(Source source) => Framed(source: source);

  @override
  Widget build(BuildContext context) =>
      Column(children: [_row(_own), Asked(source: Sources.tags)]);
}

class LostPage extends StatelessWidget {
  const LostPage(this.known, {super.key});

  final Map<String, Source> known;

  @override
  Widget build(BuildContext context) => Shelf(source: known['x']!);
}

class Plot {}

extension Digging on Plot {
  Future<void> dig() async {}
  int rows() => 1;
}

class Shed {
  bool save() => true;
  bool keep() => true;
  int sweep() => 0;
  String name() => '';
  bool full() => false;
}

final shed = Shed();

class ShedPage extends StatefulWidget {
  const ShedPage({super.key, this.hook});

  final dynamic hook;

  @override
  State<ShedPage> createState() => _ShedPageState();
}

class _ShedPageState extends State<ShedPage> {
  var _saved = false;
  var _title = '';

  void _sweep() {
    shed.sweep();
  }

  @override
  Widget build(BuildContext context) => Column(children: [
        GestureDetector(key: const ValueKey('save'), onTap: () => shed.save()),
        GestureDetector(key: const ValueKey('keep'), onTap: shed.keep),
        GestureDetector(key: const ValueKey('sweep'), onTap: _sweep),
        GestureDetector(key: const ValueKey('dig'), onTap: () => Plot().dig()),
        GestureDetector(
            key: const ValueKey('rows'),
            onTap: () => setState(() => _title = '${Plot().rows()}')),
        GestureDetector(
            key: const ValueKey('check'),
            onTap: () {
              if (shed.full()) setState(() => _saved = true);
            }),
        GestureDetector(key: const ValueKey('hook'), onTap: widget.hook),
        Text(_saved ? _title : shed.name()),
      ]);
}

/// A source given to a function that has no name of its own must not stop the reader.
Future<void> apply(Future<void> Function(Source) run, bool other) async {
  await run(orderList);
  await (other ? run : run)(orderList);
}

/// A shared widget that is given how to open, not what.
class Streamed extends StatefulWidget {
  const Streamed({super.key, required this.open});

  final Stream<int> Function() open;

  @override
  State<Streamed> createState() => _StreamedState();
}

class _StreamedState extends State<Streamed> {
  late final _stream = widget.open();

  @override
  Widget build(BuildContext context) =>
      StreamBuilder(stream: _stream, builder: (context, _) => const SizedBox());
}

class Viewed extends StatelessWidget {
  const Viewed(this.source, {super.key});

  final Source source;

  @override
  Widget build(BuildContext context) => Streamed(open: () => feed.watch(source));
}

class Once extends StatefulWidget {
  const Once({super.key, required this.load});

  final Future<void> Function() load;

  @override
  State<Once> createState() => _OnceState();
}

class _OnceState extends State<Once> {
  late final _answer = widget.load();

  @override
  Widget build(BuildContext context) =>
      FutureBuilder(future: _answer, builder: (context, _) => const SizedBox());
}

class ViewedPage extends StatelessWidget {
  const ViewedPage({super.key});

  @override
  Widget build(BuildContext context) =>
      Column(children: [
        Viewed(orderDetail('2')),
        Once(load: Plot().dig),
        // Made in place: named by what it loads with, not by its class.
        Shelf(source: Source(() => feed.pull())),
      ]);
}
