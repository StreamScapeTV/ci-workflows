// @dart=3.10
/// The devices of Agent State NS-55.3 that `flutter test` can draw, the
/// binding that draws them and the fonts.
library;

import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:ui' as ui;

import 'package:flutter/foundation.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/scheduler.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

/// The live binding, drawing the whole view and nothing of its own on it. The
/// automated binding would not let pictures and timers of the app run.
class DrawingBinding extends LiveTestWidgetsFlutterBinding {
  static DrawingBinding? _instance;

  static DrawingBinding ensureInitialized() => _instance ??= DrawingBinding();

  /// Where the app's code runs. The live binding builds its frames and hands
  /// out its taps in the test's zone, where one error of work nobody waits for
  /// ends the whole test; these bring them back.
  Zone? appZone;

  T _inApp<T>(T Function() body) {
    final zone = appZone;
    return zone == null ? body() : zone.run(body);
  }

  @override
  void drawFrame() => _inApp(super.drawFrame);

  @override
  void dispatchEvent(PointerEvent event, HitTestResult? hitTestResult) =>
      _inApp(() => super.dispatchEvent(event, hitTestResult));

  @override
  void addPostFrameCallback(
    FrameCallback callback, {
    String debugLabel = 'callback',
  }) => super.addPostFrameCallback(
    appZone?.bindUnaryCallback(callback) ?? callback,
    debugLabel: debugLabel,
  );

  @override
  ViewConfiguration createViewConfigurationFor(RenderView renderView) {
    final view = renderView.flutterView;
    return TestViewConfiguration.fromView(
      size: view.physicalSize / view.devicePixelRatio,
      view: view,
    );
  }

  /// No label with the test's name in the picture.
  @override
  void setLabel(String value) {}

  /// Errors are reported once, at the end.
  @override
  void reportExceptionNoticed(FlutterErrorDetails exception) {}
}

class Surface {
  const Surface(
    this.size,
    this.platform, {
    this.top = 0,
    this.bottom = 0,
    this.ratio = 2,
  });

  /// In logical pixels.
  final Size size;
  final TargetPlatform platform;

  /// The safe area.
  final double top;
  final double bottom;

  /// Pixels of the picture for one logical pixel.
  final double ratio;

  /// The picture: the device's own whole pixels, which [size] times [ratio]
  /// only comes near.
  Size get pixels => Size(
    (size.width * ratio).roundToDouble(),
    (size.height * ratio).roundToDouble(),
  );

  /// Size, safe area, platform and appearance, as the app sees them.
  void apply(WidgetTester tester, {bool dark = false}) {
    debugDefaultTargetPlatformOverride = platform;
    final padding = FakeViewPadding(top: top * ratio, bottom: bottom * ratio);
    tester.view
      ..devicePixelRatio = ratio
      ..physicalSize = pixels
      ..padding = padding
      ..viewPadding = padding;
    tester.platformDispatcher
      ..clearAccessibilityFeaturesTestValue()
      ..platformBrightnessTestValue = dark ? Brightness.dark : Brightness.light
      ..clearTextScaleFactorTestValue();
    tester.binding.handleAppLifecycleStateChanged(ui.AppLifecycleState.resumed);
  }

  void reset(WidgetTester tester) {
    debugDefaultTargetPlatformOverride = null;
    tester.view.reset();
    tester.platformDispatcher.clearAllTestValues();
  }
}

const devices = <String, Surface>{
  'iphone': Surface(Size(402, 874), TargetPlatform.iOS, top: 62, bottom: 34),
  'ipad': Surface(Size(1194, 834), TargetPlatform.iOS, top: 24, bottom: 20),
  'android-phone': Surface(
    // 1080 x 2400 pixels.
    Size(1080 / 2.625, 2400 / 2.625),
    TargetPlatform.android,
    top: 28,
    bottom: 24,
    ratio: 2.625,
  ),
  'android-tablet': Surface(
    Size(1280, 800),
    TargetPlatform.android,
    top: 28,
    bottom: 24,
  ),
  'macos': Surface(Size(1440, 900), TargetPlatform.macOS),
  'windows': Surface(Size(1440, 900), TargetPlatform.windows),
  'linux': Surface(Size(1440, 900), TargetPlatform.linux),
};

/// The families a platform's own text asks for. Apple's and Microsoft's may not
/// be copied, and Roboto stands in for them.
const _textFamilies = [
  'Roboto',
  'CupertinoSystemText',
  'CupertinoSystemDisplay',
  '.AppleSystemUIFont',
  '.SF UI Text',
  '.SF UI Display',
  'Segoe UI',
];

/// The usual names of a fixed-width font. Roboto Mono of the Flutter SDK
/// stands in for all of them, the same file on every system.
const _monoFamilies = [
  'monospace',
  'ui-monospace',
  'Menlo',
  'Monaco',
  'Courier',
  'Courier New',
  'Consolas',
  'SF Mono',
  'SFMono-Regular',
  'Roboto Mono',
  'RobotoMono',
];

/// Every family that has a font after [loadFonts], with its files.
final loadedFonts = <String, List<ByteData>>{};

/// The files of the SDK's [folder] whose name starts with [prefix].
List<ByteData> _sdkFonts(String folder, String prefix) {
  final sdk =
      Platform.environment['FLUTTER_ROOT'] ??
      (throw StateError('FLUTTER_ROOT is not set; use flutter test.'));
  final directory = Directory('$sdk/bin/cache/$folder');
  // A family without its file is named by the picture that asks for it.
  if (!directory.existsSync()) return const [];
  return directory
      .listSync()
      .whereType<File>()
      .where((file) => file.uri.pathSegments.last.startsWith(prefix))
      .map((file) => file.readAsBytesSync().buffer.asByteData())
      .toList();
}

Future<void> _load(String family, Iterable<Future<ByteData>> fonts) async {
  if (fonts.isEmpty) return;
  final files = loadedFonts[family] = await Future.wait(fonts);
  final loader = FontLoader(family);
  for (final file in files) {
    loader.addFont(Future.value(file));
  }
  await loader.load();
}

/// Loads the fonts of the app and of the Flutter SDK: `flutter test` draws
/// boxes for every family nobody loaded.
Future<void> loadFonts() async {
  final manifest =
      jsonDecode(await rootBundle.loadString('FontManifest.json')) as List;
  for (final family in manifest.cast<Map<String, dynamic>>()) {
    final fonts = (family['fonts'] as List).cast<Map<String, dynamic>>();
    await _load(family['family'] as String, [
      for (final font in fonts) rootBundle.load(font['asset'] as String),
    ]);
  }
  final roboto = _sdkFonts('artifacts/material_fonts', 'Roboto-');
  for (final family in _textFamilies) {
    await _load(family, roboto.map(Future.value));
  }
  final mono = _sdkFonts(
    'dart-sdk/bin/resources/devtools/assets/fonts/Roboto_Mono',
    'RobotoMono-',
  );
  // A family the app ships itself stays as the app has it.
  for (final family in _monoFamilies) {
    if (loadedFonts.containsKey(family)) continue;
    await _load(family, mono.map(Future.value));
  }
  // Only a text that names it in its fontFamilyFallback draws with it.
  final cjk = Platform.environment['SHOT_CJK_FONT'] ?? '';
  if (cjk.isNotEmpty && !loadedFonts.containsKey('Noto Sans CJK')) {
    final file = File(cjk).readAsBytesSync().buffer.asByteData();
    await _load('Noto Sans CJK', [Future.value(file)]);
  }
}

/// The app's frame as it is drawn.
Future<Uint8List> renderPng(WidgetTester tester, Surface surface) async {
  final view = tester.binding.renderViews.first;
  // ignore: invalid_use_of_protected_member
  final layer = view.layer! as OffsetLayer;
  final image = await layer.toImage(Offset.zero & surface.pixels);
  final bytes = await image.toByteData(format: ui.ImageByteFormat.png);
  image.dispose();
  return bytes!.buffer.asUint8List();
}
