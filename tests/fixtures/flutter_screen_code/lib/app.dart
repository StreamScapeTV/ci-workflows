import 'package:parts/parts.dart';

import 'pages.dart';
import 'work.dart';

const plantsPath = '/plants';

final addresses = [
  Address(path: plantsPath, builder: (_) => const PlantsPage()),
  Address(
    path: '/tools',
    builder: (_) => const ToolsPage(),
    routes: [Address(path: ':tool', builder: (tool) => ToolPage(tool))],
  ),
  Address(path: '/water', builder: (_) => const WaterPage()),
  Address(path: '/beds', builder: (_) => const BedsPage(hook: null)),
  Address(path: '/jobs', builder: (_) => const JobsPage()),
  Door(path: '/menu', build: (_) => const MenuPage()),
  Address(path: '/lists/:list', builder: (list) => ListPage(list)),
];
