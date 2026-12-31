# frozen_string_literal: true

# The App Store part of the store connector against stand-ins of Fastlane's objects; run by test_store_sync.py.
require_relative "../scripts/ci/store/app_store"

def check(what, was, expected)
  abort("#{what}: #{was.inspect}, expected #{expected.inspect}") unless was == expected
end

# An object of App Store Connect: attributes that can be read, and `update`, which notes that it was called.
class Thing
  attr_reader :held, :updates

  def initialize(**held) = (@held, @updates = held, 0)
  def respond_to_missing?(name, _ = false) = @held.key?(name)
  def method_missing(name, *) = @held.key?(name) ? @held[name] : super
  def update(attributes:) = (@updates += 1) && @held.merge!(attributes)
end

class Picture < Thing
  def delete! = held[:from].delete(self)
end

class PictureSet < Thing
  def upload_screenshot(path:, wait_for_processing:)
    raise "wait" unless wait_for_processing

    Picture.new(id: path, source_file_checksum: "md5 of #{path}", from: app_screenshots).tap { |p| app_screenshots << p }
  end

  def reorder_screenshots(app_screenshot_ids:) = app_screenshots.sort_by! { |p| app_screenshot_ids.index(p.id) }
end

class Info < Thing
  def update_categories(category_id_map:)
    held[:primary_category] = Thing.new(id: category_id_map[:primary_category_id])
  end
end

def shop(state)
  shots = []
  2.times { |n| shots << Picture.new(id: "old#{n}", source_file_checksum: "md5 of old#{n}", from: shots) }
  set = PictureSet.new(screenshot_display_type: "APP_IPHONE_67", app_screenshots: shots)
  text = Thing.new(locale: "en-US", description: "Old", keywords: "cart", support_url: nil, get_app_screenshot_sets: [set])
  detail = Thing.new(notes: "Notes", contact_first_name: "A", contact_last_name: "B", contact_email: "a@example.invalid", contact_phone: "+1")
  version = Thing.new(platform: "IOS", app_version_state: state, created_date: "2026", get_app_store_version_localizations: [text],
                      fetch_app_store_review_detail: detail)
  info = Info.new(get_app_info_localizations: [Thing.new(locale: "en-US", name: "Shop", subtitle: nil)],
                  primary_category: Thing.new(id: "BUSINESS"), secondary_category: Thing.new(id: "PRODUCTIVITY"))
  [Thing.new(get_app_store_versions: [version], fetch_edit_app_info: info), text, shots, info]
end

def row(field, value, language: "en-US", write: true) = { "field" => field, "language" => language, "value" => value, "write" => write }
def did(rows) = rows.map { |r| r["did"] }

contact = "First name: A\nLast name: B\nEmail: a@example.invalid\nPhone: +1"
rows = [row("name", "Shop"), row("description", "New"), row("keywords", "x", write: false), row("review_contact", contact, language: ""),
        row("categories", "Primary: Health & Fitness.", language: ""), row("price", "free", language: ""), row("screenshots_ipad_13", [], language: "de-DE"),
        row("screenshots_iphone_6_9", [{ "md5" => "md5 of new", "path" => "new" }, { "md5" => "md5 of old1", "path" => "old1" }]), row("subtitle", nil)]

app, text, shots, info = shop("PREPARE_FOR_SUBMISSION")
seen = AppStore.new(app).run(rows, false)
check("shown", did(seen), %w[same would_change read same would_change cannot cannot would_change read])
check("what the store has", seen[1]["live"], "Old")
check("the categories in words", seen[4]["live"], "Primary: Business. Secondary: Productivity.")
check("nothing saved", [text.updates, shots.size], [0, 2])

saved = AppStore.new(app).run(rows, true)
check("saved", did(saved), %w[same changed read same changed cannot cannot changed read])
check("only the changed row", [text.description, text.keywords, text.updates], ["New", "cart", 1])
check("the pictures in their order", shots.map(&:id), %w[new old1])
check("the category", info.primary_category.id, "HEALTH_AND_FITNESS")

%w[WAITING_FOR_REVIEW IN_REVIEW READY_FOR_DISTRIBUTION].each do |state|
  app, text, = shop(state)
  store = AppStore.new(app)
  check("#{state}: nothing saved", [store.run(rows, true)[1]["did"], text.updates], ["cannot", 0])
  check("#{state}: why", store.note.match?(/review is running|No version/), true)
end
check("a contact that cannot be read", AppStore.new(app).look(row("review_contact", "Call us", language: ""))["did"], "cannot")

# iOS is being prepared and the Mac version is live: a text that stands in both is saved in neither, as Apple may publish it at once.
app, text, = shop("PREPARE_FOR_SUBMISSION")
mac = Thing.new(locale: "en-US", description: "Old")
live = Thing.new(platform: "MAC_OS", app_version_state: "READY_FOR_DISTRIBUTION", created_date: "2025", get_app_store_version_localizations: [mac])
app.held[:get_app_store_versions] << live
one = AppStore.new(app).run([row("description", "New")], true)[0]
check("a live version beside it", [one["did"], one["why"], text.updates, mac.updates], ["cannot", LIVE, 0, 0])

# A version without review details yet (Fastlane raises), and a picture row that holds a text.
app, = shop("PREPARE_FOR_SUBMISSION")
version = app.get_app_store_versions.first
version.define_singleton_method(:fetch_app_store_review_detail) { raise "No data" }
made = nil
version.define_singleton_method(:create_app_store_review_detail) { |attributes:| made = attributes }
rows = [row("review_notes", "Notes", language: ""), row("screenshots_iphone_6_9", "store/a.png")]
check("no review details, no pictures", did(AppStore.new(app).run(rows, false)), %w[would_change cannot])
AppStore.new(app).run(rows, true)
check("the review details are made", made, { notes: "Notes" })

# A language the store does not have: added with its first text, the app information with its name.
class Languages < Thing
  def create_app_store_version_localization(attributes:) = held[:get_app_store_version_localizations] << Thing.new(description: nil, keywords: nil, **attributes)
  def create_app_info_localization(attributes:) = held[:get_app_info_localizations] << Thing.new(subtitle: nil, **attributes)
end
app, = shop("PREPARE_FOR_SUBMISSION")
app.held[:get_app_store_versions] = [Languages.new(**app.get_app_store_versions.first.held)]
app.held[:fetch_edit_app_info] = Languages.new(**app.fetch_edit_app_info.held)
rows = [row("name", "Laden", language: "de-DE"), row("subtitle", "Klein", language: "de-DE"), row("description", "Neu", language: "de-DE"),
        row("keywords", "korb", language: "de-DE"), row("subtitle", "Petit", language: "fr-FR"), row("support_url", "Not used")]
check("new languages shown", did(AppStore.new(app).run(rows, false)), %w[would_change would_change would_change would_change would_change same])
check("new languages saved", did(AppStore.new(app).run(rows, true)), %w[changed changed changed changed cannot same])
made = app.get_app_store_versions.first.get_app_store_version_localizations.last
check("one localization with both texts", [made.locale, made.description, made.keywords], %w[de-DE Neu korb])

# What is sold: a language is added or changed with its texts, a product that Apple reviews is left alone.
class Api
  attr_reader :sent

  def initialize(held) = (@held, @sent = held, [])
  def get(path, _) = Struct.new(:body).new({ "data" => @held.fetch(path, []) })

  def post(path, body)
    @sent << [path, body[:data][:relationships].values.first[:data][:id]]
    list = body[:data][:relationships].values.first[:data].then { |to| "#{to[:type] == 'inAppPurchases' ? 'v2' : 'v1'}/#{to[:type]}/#{to[:id]}/#{path[3..]}" }
    (@held[list] ||= []) << { "id" => "new", "attributes" => body[:data][:attributes].transform_keys(&:to_s) }
  end

  def patch(path, body)
    @sent << [path, body[:data][:id]]
    @held.values.flatten.find { |x| x["id"] == body[:data][:id] }["attributes"].merge!(body[:data][:attributes])
  end
end
def item(id, **attributes) = { "id" => id, "attributes" => attributes.transform_keys(&:to_s) }
app, = shop("PREPARE_FOR_SUBMISSION")
app.held[:id] = "1"
api = Api.new({ "v1/apps/1/subscriptionGroups" => [item("g", referenceName: "Pro group")],
                "v1/subscriptionGroups/g/subscriptions" => [item("s", productId: "yearly", state: "READY_TO_SUBMIT")],
                "v1/subscriptions/s/subscriptionLocalizations" => [item("t", locale: "de-DE", name: "Pro", description: "Alt")],
                "v1/apps/1/inAppPurchasesV2" => [item("p", productId: "forever", state: "READY_TO_SUBMIT"), item("q", productId: "old", state: "IN_REVIEW")] })
rows = [row("purchase_texts", "Pro group | Pro\nyearly | Pro | Neu\nforever | Pro | Einmal", language: "de-DE"),
        row("purchase_texts", "old | Pro | Neu", language: "de-DE"), row("purchase_texts", "none | Pro | Neu", language: "de-DE")]
check("what is sold, shown", did(AppStore.new(app, api).run(rows, false)), %w[would_change cannot cannot])
check("nothing sent", api.sent, [])
check("what is sold, saved", did(AppStore.new(app, api).run(rows, true)), %w[changed cannot cannot])
check("each text at its product", api.sent, [["v1/subscriptionGroupLocalizations", "g"], ["v1/subscriptionLocalizations/t", "t"], ["v1/inAppPurchaseLocalizations", "p"]])
