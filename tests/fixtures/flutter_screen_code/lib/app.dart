import 'package:parts/parts.dart';

import 'pages.dart';

const plantsPath = '/plants';

final addresses = [
  Address(path: plantsPath, builder: (_) => const PlantsPage()),
  Address(
    path: '/tools',
    builder: (_) => const ToolsPage(),
    routes: [Address(path: ':tool', builder: (tool) => ToolPage(tool))],
  ),
  Address(path: '/lists/:list', builder: (list) => ListPage(list)),
];
