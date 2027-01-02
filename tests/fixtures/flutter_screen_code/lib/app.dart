import 'package:parts/parts.dart';

import 'loads.dart';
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
  Address(path: '/orders', builder: (_) => const OrdersPage()),
  Address(path: '/order', builder: (id) => OrderPage(id)),
  Address(path: '/recent', builder: (_) => const RecentPage()),
  Address(path: '/lost', builder: (_) => const LostPage({})),
  Address(path: '/viewed', builder: (_) => const ViewedPage()),
  Address(path: '/shed', builder: (_) => const ShedPage()),
  Door(path: '/menu', build: (_) => const MenuPage()),
  Address(path: '/lists/:list', builder: (list) => ListPage(list)),
];
