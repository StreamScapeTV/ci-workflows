# frozen_string_literal: true

# The rows of the App Store, read and saved with Fastlane's own library (Agent State NS-56.23). sync.py runs it: standard input is
# {"app", "save", "rows": [{"field", "language", "value", "write"}]}, the last line printed {"rows": [...], "note"}.
# It saves into the version that is being prepared and nothing else, and adds a language there that Agent State has texts for: it makes no version, submits nothing, touches no review and no price.
require "json"

# What a row stands in: the localization of the version or of the app information, and the attribute there.
VERSION_TEXTS = { "description" => :description, "promotional_text" => :promotional_text, "keywords" => :keywords,
                  "whats_new" => :whats_new, "support_url" => :support_url, "marketing_url" => :marketing_url }.freeze
INFO_TEXTS = { "name" => :name, "subtitle" => :subtitle, "privacy_url" => :privacy_policy_url }.freeze
PICTURES = { "screenshots_iphone_6_9" => %w[IOS APP_IPHONE_67], "screenshots_iphone_6_3" => %w[IOS APP_IPHONE_61],
             "screenshots_ipad_13" => %w[IOS APP_IPAD_PRO_3GEN_129],
             "screenshots_mac" => %w[MAC_OS APP_DESKTOP] }.freeze
CONTACT = { "First name" => :contact_first_name, "Last name" => :contact_last_name,
            "Email" => :contact_email, "Phone" => :contact_phone }.freeze
CATEGORIES = { "Primary" => :primary_category_id, "Secondary" => :secondary_category_id }.freeze
EDITABLE = %w[PREPARE_FOR_SUBMISSION DEVELOPER_REJECTED REJECTED METADATA_REJECTED INVALID_BINARY].freeze
IN_REVIEW = %w[WAITING_FOR_REVIEW IN_REVIEW READY_FOR_REVIEW].freeze
SET_LIMIT = 10
NOT_USED = "Not used" # the store holds nothing there
NO_PICTURES = "Agent State holds a text and no pictures for it: upload them with work store picture."
# Apple publishes some changes of a live version at once (the promotional text), so none is made there.
LIVE = "It also stands in a version or app information that is not being prepared: nothing is saved there."

# What is sold: how Apple's API names it, its texts and the link from a text back to it. Only a product that Apple is not looking at is changed.
Sold = Struct.new(:texts, :list, :link, :link_type)
SOLD = { group: Sold.new("subscriptionGroupLocalizations", "v1/subscriptionGroups", "subscriptionGroup", "subscriptionGroups"),
         subscription: Sold.new("subscriptionLocalizations", "v1/subscriptions", "subscription", "subscriptions"),
         purchase: Sold.new("inAppPurchaseLocalizations", "v2/inAppPurchases", "inAppPurchaseV2", "inAppPurchases") }.freeze
SOLD_OPEN = [nil, "MISSING_METADATA", "PREPARE_FOR_SUBMISSION", "READY_TO_SUBMIT", "DEVELOPER_ACTION_NEEDED", "DEVELOPER_REJECTED", "REJECTED"].freeze
SOLD_FORM = "Write one line for each: product id | name | description, and for a subscription group: its reference name | name."

class Refused < StandardError; end

def in_short(error) = error.message.split.join(" ")[0, 400]

# One place in the store that holds a row: what it holds, whether it may be changed, and how another value is saved there.
Place = Struct.new(:now, :open, :save)

class AppStore
  def initialize(app, api = nil)
    @app = app
    @api = api
    versions = app.get_app_store_versions
    @in_review = versions.any? { |v| IN_REVIEW.include?(v.app_version_state) }
    @versions = versions.group_by(&:platform).transform_values do |all|
      all.find { |v| editable?(v) } || all.max_by { |v| v.created_date.to_s }
    end
    @edited = app.fetch_edit_app_info
    @info = @edited || app.fetch_live_app_info
  end

  def note
    return "A review is running at Apple: nothing is saved until it has ended." if @in_review

    "No version is being prepared: nothing can be saved." if @versions.values.none? { |v| editable?(v) }
  end

  def run(rows, save)
    seen = rows.map { |row| look(row) }
    return seen unless save

    seen.zip(rows).each { |one, row| write(one, row) if one["did"] == "would_change" }
    after = AppStore.new(@app, @api)
    seen.zip(rows).map { |one, row| one["did"] == "changed" ? read_back(after.look(row)) : one }
  end

  # The row as the store has it: `same`, `would_change`, `read` (it is not to be written), or `cannot` with why.
  def look(row)
    want = wanted(row)
    places = places(row)
    other = places.find { |p| !same?(p.now, want) }
    did = if want.nil? then "read" elsif other.nil? then "same" elsif row["write"] then "would_change" else "read" end
    why = note || (LIVE if places.any? { |p| !p.open && !same?(p.now, want) }) if did == "would_change"
    did = "cannot" if why
    about(row).merge("did" => did, "why" => why, "live" => did == "same" ? nil : said(row, (other || places.first).now)).compact
  rescue Refused => e
    about(row).merge("did" => "cannot", "why" => e.message)
  end

  private

  def about(row) = { "field" => row["field"], "language" => row["language"] }
  def editable?(version) = EDITABLE.include?(version.app_version_state)

  def read_back(one)
    return one.merge("did" => "changed") if one["did"] == "same"

    one.merge("did" => "cannot", "why" => "The App Store has another value after it was saved.")
  end

  def write(one, row)
    want = wanted(row)
    places(row).each { |p| p.save.call(want) unless same?(p.now, want) }
    one["did"] = "changed"
  rescue Refused => e
    one.merge!("did" => "cannot", "why" => e.message)
  rescue StandardError => e
    one.merge!("did" => "cannot", "why" => "Apple: #{in_short(e)}")
  end

  def places(row)
    field = row["field"]
    found = if VERSION_TEXTS[field]
              @versions.values.flat_map { |v| version_texts(v, row, VERSION_TEXTS[field]) }
            elsif INFO_TEXTS[field] then info_texts(row, INFO_TEXTS[field])
            elsif PICTURES[field] then pictures(row)
            elsif field == "categories" then categories
            elsif field == "review_contact" then details(CONTACT.values)
            elsif field == "review_notes" then details([:notes])
            elsif field == "purchase_texts" then purchases(row)
            else raise Refused, "Not written by this program: an agent in the browser, or the owner."
            end
    raise Refused, "The App Store has no place for it yet: no version, or not this language." if found.empty?

    found
  end

  # The names and descriptions of what is sold, in the language of the row.
  def purchases(row)
    wanted(row).map do |key, texts|
      kind, one = sold[key] || raise(Refused, "The App Store sells no #{key}.")
      way = SOLD[kind]
      held = data("#{way.list}/#{one['id']}/#{way.texts}").find { |t| t.dig("attributes", "locale") == row["language"] }
      Place.new({ key => held && held["attributes"].slice(*texts.keys) }, SOLD_OPEN.include?(one.dig("attributes", "state")),
                ->(_) { save_sold(way, one["id"], held, row["language"], texts) })
    end
  end

  def save_sold(way, id, held, locale, texts)
    return @api.patch("v1/#{way.texts}/#{held['id']}", { data: { type: way.texts, id: held["id"], attributes: texts } }) if held

    @api.post("v1/#{way.texts}", { data: { type: way.texts, attributes: { locale: locale, **texts.transform_keys(&:to_sym) },
                                           relationships: { way.link => { data: { type: way.link_type, id: id } } } } })
  end

  def sold
    @sold ||= begin
      groups = data("v1/apps/#{@app.id}/subscriptionGroups")
      subscriptions = groups.flat_map { |g| data("v1/subscriptionGroups/#{g['id']}/subscriptions") }
      { group: groups, subscription: subscriptions, purchase: data("v1/apps/#{@app.id}/inAppPurchasesV2") }.flat_map do |kind, all|
        all.map { |x| [x["attributes"][kind == :group ? "referenceName" : "productId"], [kind, x]] }
      end.to_h
    end
  end

  def data(path) = @api.get(path, { limit: 50 }).body["data"]

  # A language that the store does not have yet is added with its first text.
  def version_texts(version, row, attribute)
    found = texts(version.get_app_store_version_localizations, row, attribute, editable?(version))
    return found if found.any? || !editable?(version) || row["language"].to_s.empty?

    [Place.new(nil, true, ->(value) { version.create_app_store_version_localization(attributes: { locale: row["language"], attribute => value }) })]
  end

  # Apple takes a new language of the app information only with its name.
  def info_texts(row, attribute)
    found = texts(@info ? @info.get_app_info_localizations : [], row, attribute, !@edited.nil?)
    return found if found.any? || @edited.nil? || row["language"].to_s.empty?

    [Place.new(nil, true, lambda { |value|
      raise Refused, "This language needs its name first." unless attribute == :name

      @edited.create_app_info_localization(attributes: { locale: row["language"], name: value })
    })]
  end

  def texts(localizations, row, attribute, open)
    chosen = row["language"].to_s.empty? ? localizations : localizations.select { |l| l.locale == row["language"] }
    chosen.map { |l| Place.new(l.public_send(attribute), open, ->(value) { l.update(attributes: { attribute => value }) }) }
  end

  def details(attributes)
    @versions.values.map do |version|
      detail = review_detail(version)
      now = attributes.to_h { |a| [a, detail&.public_send(a)] }
      Place.new(now, editable?(version), lambda { |value|
        detail ? detail.update(attributes: value) : version.create_app_store_review_detail(attributes: value)
      })
    end
  end

  # Fastlane raises "No data" for a version that has no review details yet.
  def review_detail(version)
    version.fetch_app_store_review_detail
  rescue RuntimeError => e
    e.message == "No data" ? nil : raise
  end

  def categories
    return [] unless @info

    now = { primary_category_id: @info.primary_category&.id, secondary_category_id: @info.secondary_category&.id }
    [Place.new(now, !@edited.nil?, ->(value) { @info.update_categories(category_id_map: value) })]
  end

  def pictures(row)
    platform, type = PICTURES[row["field"]]
    version = @versions[platform] or return []
    version.get_app_store_version_localizations.select { |l| l.locale == row["language"] }.map do |l|
      set = l.get_app_screenshot_sets.find { |s| s.screenshot_display_type == type }
      now = (set&.app_screenshots || []).map(&:source_file_checksum)
      Place.new(now, editable?(version), ->(_) { save_pictures(l, set, type, row["value"]) })
    end
  end

  # The new pictures are there before an old one goes, as far as Apple's limit for a set allows.
  def save_pictures(localization, set, type, wanted)
    raise Refused, "More than #{SET_LIMIT} pictures." if wanted.size > SET_LIMIT

    set ||= localization.create_app_screenshot_set(attributes: { screenshotDisplayType: type })
    old = set.app_screenshots || []
    ids = {}
    wanted.each { |w| ids[w["md5"]] = old.find { |s| s.source_file_checksum == w["md5"] }&.id }
    stale = old.reject { |s| ids.value?(s.id) }
    wanted.reject { |w| ids[w["md5"]] }.each_with_index do |w, n|
      stale.shift.delete! if old.size + n >= SET_LIMIT && stale.any?
      ids[w["md5"]] = set.upload_screenshot(path: w["path"], wait_for_processing: true).id
    end
    stale.each(&:delete!)
    set.reorder_screenshots(app_screenshot_ids: wanted.map { |w| ids[w["md5"]] })
  end

  # What Agent State wants, in the form the store holds it; nil when nothing is wanted.
  def wanted(row)
    value = row["value"]
    return nil if value.nil?
    return "" if value == NOT_USED && (VERSION_TEXTS[row["field"]] || INFO_TEXTS[row["field"]])

    case row["field"]
    when *PICTURES.keys then value.is_a?(Array) ? value.map { |p| p["md5"] } : raise(Refused, NO_PICTURES)
    when "review_notes" then { notes: value }
    when "review_contact" then contact(value)
    when "categories" then category_ids(value)
    when "purchase_texts" then sold_texts(value)
    else value
    end
  end

  def contact(text)
    said = text.lines.to_h { |line| line.split(":", 2).map(&:strip).then { |k, v| [CONTACT[k], v] } }
    return said.slice(*CONTACT.values) if CONTACT.values.all? { |a| !said[a].to_s.empty? }

    raise Refused, "Write it as four lines: First name: ..., Last name: ..., Email: ..., Phone: ..."
  end

  def sold_texts(text)
    text.lines.map(&:strip).reject(&:empty?).to_h do |line|
      key, *texts = line.split("|").map(&:strip)
      raise Refused, SOLD_FORM unless [1, 2].include?(texts.size) && !texts.first.empty?

      [key, %w[name description].zip(texts).to_h.compact]
    end
  end

  def category_ids(text)
    primary = text[/primary:?\s+([^.,;\n]+)/i, 1]
    raise Refused, "Write it as: Primary: Developer Tools. Secondary: Productivity." unless primary

    secondary = text[/secondary:?\s+([^.,;\n]+)/i, 1]
    { primary_category_id: category_id(primary), secondary_category_id: secondary && category_id(secondary) }.compact
  end

  def category_id(name) = name.strip.gsub("&", "and").upcase.gsub(/\s+/, "_")

  # A part the wanted value does not name (no secondary category) is left as it is.
  def same?(now, want)
    return now.all? { |k, held| plain(held) == plain(want[k]) } if want.is_a?(Hash) && want.values.first.is_a?(Hash)
    return want.all? { |k, v| plain(now[k]) == plain(v) } if want.is_a?(Hash)

    want.is_a?(Array) ? now == want : plain(now) == plain(want)
  end

  def plain(value)
    value.to_s.delete("\r").gsub(/[ \t]+\n/, "\n").strip
  end

  # What the store holds, in words Agent State keeps; nil when it holds nothing.
  def said(row, now)
    text = case row["field"]
           when *PICTURES.keys then now.empty? ? "" : "#{now.size} pictures, not the wanted ones"
           when "review_notes" then now[:notes]
           when "review_contact" then CONTACT.filter_map { |k, a| "#{k}: #{now[a]}" if now[a] }.join("\n")
           when "categories"
             CATEGORIES.filter_map { |k, a| "#{k}: #{now[a].split('_').map(&:capitalize).join(' ')}." if now[a] }.join(" ")
           when "purchase_texts" then now.map { |k, t| [k, *t&.values].join(" | ") if t }.compact.join("\n")
           else now
           end
    text.to_s.empty? ? nil : text
  end
end

if $PROGRAM_NAME == __FILE__
  require "spaceship"
  begin
    asked = JSON.parse($stdin.read)
    Spaceship::ConnectAPI.token = Spaceship::ConnectAPI::Token.create(key_id: ENV.fetch("APP_STORE_CONNECT_KEY_ID"),
      issuer_id: ENV.fetch("APP_STORE_CONNECT_ISSUER_ID"), key: ENV.fetch("APP_STORE_CONNECT_API_KEY_P8_BASE64"),
      is_key_content_base64: true, in_house: false)
    app = Spaceship::ConnectAPI::App.find(asked["app"]) or abort("the App Store has no app #{asked['app']}")
    store = AppStore.new(app, Spaceship::ConnectAPI.client.tunes_request_client)
    puts JSON.generate({ "rows" => store.run(asked["rows"], asked["save"]), "note" => store.note })
  rescue StandardError => e
    abort(in_short(e))
  end
end
