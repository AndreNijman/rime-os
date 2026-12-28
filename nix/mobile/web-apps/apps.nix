# The services rime.webApps offers. docs/nixos/web-apps.md.
#
#   keywords  what else someone would type to find it, besides its name.
#   icon      an icon from Papirus, copied at build time. Without one the app gets its first letter on `colour`.
#   wide      the page needs more than a phone's width even in its phone layout; it scrolls sideways.
{
  aliexpress = { name = "AliExpress"; url = "https://www.aliexpress.com/"; category = "Network"; keywords = "shopping shop buy"; colour = "#e43225"; wide = true; };
  amazon = { name = "Amazon"; url = "https://www.amazon.com.au/"; category = "Network"; keywords = "shopping shop buy"; icon = "amazon-store"; wide = true; };
  canva = { name = "Canva"; url = "https://www.canva.com/"; category = "Graphics"; keywords = "design poster slides"; colour = "#7d2ae8"; };
  chatgpt = { name = "ChatGPT"; url = "https://chatgpt.com/"; category = "Utility"; keywords = "OpenAI GPT AI assistant"; colour = "#0f0f0f"; };
  claude = { name = "Claude"; url = "https://claude.ai/"; category = "Utility"; keywords = "Anthropic AI assistant"; colour = "#c96442"; };
  commbank = { name = "NetBank"; url = "https://www.commbank.com.au/"; category = "Office"; keywords = "CommBank Commonwealth bank banking money"; colour = "#3a3a3a"; };
  discord = { name = "Discord"; url = "https://discord.com/app"; category = "InstantMessaging"; keywords = "chat voice server"; icon = "discord"; };
  doordash = { name = "DoorDash"; url = "https://www.doordash.com/en-AU/"; category = "Network"; keywords = "food delivery takeaway"; colour = "#eb1700"; };
  duolingo = { name = "Duolingo"; url = "https://www.duolingo.com/"; category = "Education"; keywords = "language learn"; icon = "duolingo"; };
  gemini = { name = "Gemini"; url = "https://gemini.google.com/app"; category = "Utility"; keywords = "Google AI assistant Bard"; colour = "#4a7de8"; };
  github = { name = "GitHub"; url = "https://github.com/"; category = "Development"; keywords = "git code repository"; icon = "github"; };
  gmail = { name = "Gmail"; url = "https://mail.google.com/"; category = "Email"; keywords = "email mail Google"; icon = "gmail"; };
  google-calendar = { name = "Google Calendar"; url = "https://calendar.google.com/"; category = "Calendar"; keywords = "events schedule"; icon = "google-agenda"; };
  google-docs = { name = "Google Docs"; url = "https://docs.google.com/document/"; category = "Office"; keywords = "document word"; icon = "google-docs"; };
  google-drive = { name = "Google Drive"; url = "https://drive.google.com/"; category = "Network"; keywords = "files cloud storage"; icon = "google-drive"; };
  google-find-hub = { name = "Find Hub"; url = "https://www.google.com/android/find/"; category = "Utility"; keywords = "Find My Device lost phone"; colour = "#1a73e8"; };
  google-home = { name = "Google Home"; url = "https://home.google.com/"; category = "Utility"; keywords = "smart lights"; colour = "#4285f4"; };
  google-keep = { name = "Google Keep"; url = "https://keep.google.com/"; category = "Office"; keywords = "notes list"; icon = "google-keep"; };
  google-maps = { name = "Google Maps"; url = "https://www.google.com/maps"; category = "Maps"; keywords = "directions navigation"; icon = "google-maps"; };
  google-meet = { name = "Google Meet"; url = "https://meet.google.com/"; category = "VideoConference"; keywords = "video call meeting"; icon = "google-meet"; };
  google-messages = { name = "Google Messages"; url = "https://messages.google.com/web/"; category = "InstantMessaging"; keywords = "SMS RCS text"; colour = "#1a73e8"; };
  google-news = { name = "Google News"; url = "https://news.google.com/"; category = "News"; keywords = "headlines"; colour = "#4285f4"; wide = true; };
  google-passwords = { name = "Google Passwords"; url = "https://passwords.google.com/"; category = "Utility"; keywords = "password manager login"; colour = "#1e8e3e"; };
  google-photos = { name = "Google Photos"; url = "https://photos.google.com/"; category = "Graphics"; keywords = "pictures gallery"; icon = "google-photos"; };
  google-sheets = { name = "Google Sheets"; url = "https://docs.google.com/spreadsheets/"; category = "Office"; keywords = "spreadsheet"; colour = "#188038"; };
  google-translate = { name = "Google Translate"; url = "https://translate.google.com/"; category = "Utility"; keywords = "language"; icon = "google-translate"; };
  hbo-max = { name = "HBO Max"; url = "https://play.hbomax.com/"; category = "Video"; keywords = "movies shows streaming"; colour = "#1b1b1b"; };
  instagram = { name = "Instagram"; url = "https://www.instagram.com/"; category = "Network"; keywords = "Insta IG photos reels"; icon = "instagram"; };
  kindle = { name = "Kindle"; url = "https://read.amazon.com.au/"; category = "Literature"; keywords = "books ebook reading"; colour = "#1a98d5"; };
  linkedin = { name = "LinkedIn"; url = "https://www.linkedin.com/"; category = "Network"; keywords = "jobs work"; colour = "#0a66c2"; };
  mygov = { name = "myGov"; url = "https://my.gov.au/"; category = "Office"; keywords = "government Medicare Centrelink ATO tax"; colour = "#1c7f94"; };
  netflix = { name = "Netflix"; url = "https://www.netflix.com/"; category = "Video"; keywords = "movies shows streaming"; icon = "netflix"; };
  onshape = { name = "Onshape"; url = "https://cad.onshape.com/"; category = "Engineering"; keywords = "CAD 3D design"; colour = "#3c8c2f"; };
  outlook = { name = "Outlook"; url = "https://outlook.office.com/mail/"; category = "Email"; keywords = "email mail Microsoft Office"; icon = "ms-outlook"; };
  paramount = { name = "Paramount+"; url = "https://www.paramountplus.com/au/"; category = "Video"; keywords = "movies shows streaming"; colour = "#0064ff"; };
  powerpoint = { name = "PowerPoint"; url = "https://powerpoint.cloud.microsoft/"; category = "Presentation"; keywords = "slides presentation Microsoft Office"; icon = "ms-powerpoint"; };
  proton-mail = { name = "Proton Mail"; url = "https://mail.proton.me/"; category = "Email"; keywords = "email mail"; icon = "proton-mail"; };
  proton-pass = { name = "Proton Pass"; url = "https://pass.proton.me/"; category = "Utility"; keywords = "password manager login"; icon = "proton-pass"; };
  reddit = { name = "Reddit"; url = "https://www.reddit.com/"; category = "Network"; keywords = "forum"; icon = "reddit"; };
  slack = { name = "Slack"; url = "https://app.slack.com/client"; category = "InstantMessaging"; keywords = "chat work"; icon = "slack"; };
  spotify = { name = "Spotify"; url = "https://open.spotify.com/"; category = "Audio"; keywords = "music podcasts"; icon = "spotify"; };
  steam = { name = "Steam"; url = "https://store.steampowered.com/"; category = "Game"; keywords = "games store"; icon = "steam"; };
  steam-chat = { name = "Steam Chat"; url = "https://steamcommunity.com/chat/"; category = "InstantMessaging"; keywords = "friends games messages"; icon = "steam"; };
  stremio = { name = "Stremio"; url = "https://web.stremio.com/"; category = "Video"; keywords = "movies shows streaming"; icon = "stremio"; };
  telegram = { name = "Telegram"; url = "https://web.telegram.org/k/"; category = "InstantMessaging"; keywords = "chat messages"; icon = "telegram"; };
  tiktok = { name = "TikTok"; url = "https://www.tiktok.com/"; category = "Video"; keywords = "videos"; icon = "tiktok"; };
  uber = { name = "Uber"; url = "https://m.uber.com/"; category = "Maps"; keywords = "taxi ride"; colour = "#0f0f0f"; };
  youtube = { name = "YouTube"; url = "https://m.youtube.com/"; category = "Video"; keywords = "YT videos"; icon = "youtube"; };
  youtube-music = { name = "YouTube Music"; url = "https://music.youtube.com/"; category = "Audio"; keywords = "YT Music songs"; icon = "youtube-music"; };
}
