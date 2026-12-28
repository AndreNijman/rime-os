# The services rime.webApps offers. docs/nixos/web-apps.md.
#
#   icon   an icon from Papirus, copied at build time. Without one the app gets its first letter on `colour`.
#   wide   the page needs more than a phone's width even in its phone layout; it scrolls sideways.
{
  aliexpress = { name = "AliExpress"; url = "https://www.aliexpress.com/"; category = "Network"; colour = "#e43225"; wide = true; };
  amazon = { name = "Amazon"; url = "https://www.amazon.com.au/"; category = "Network"; icon = "amazon-store"; wide = true; };
  canva = { name = "Canva"; url = "https://www.canva.com/"; category = "Graphics"; colour = "#7d2ae8"; };
  chatgpt = { name = "ChatGPT"; url = "https://chatgpt.com/"; category = "Utility"; colour = "#0f0f0f"; };
  claude = { name = "Claude"; url = "https://claude.ai/"; category = "Utility"; colour = "#c96442"; };
  commbank = { name = "NetBank"; url = "https://www.commbank.com.au/"; category = "Office"; colour = "#3a3a3a"; };
  discord = { name = "Discord"; url = "https://discord.com/app"; category = "InstantMessaging"; icon = "discord"; };
  doordash = { name = "DoorDash"; url = "https://www.doordash.com/en-AU/"; category = "Network"; colour = "#eb1700"; };
  duolingo = { name = "Duolingo"; url = "https://www.duolingo.com/"; category = "Education"; icon = "duolingo"; };
  gemini = { name = "Gemini"; url = "https://gemini.google.com/app"; category = "Utility"; colour = "#4a7de8"; };
  github = { name = "GitHub"; url = "https://github.com/"; category = "Development"; icon = "github"; };
  gmail = { name = "Gmail"; url = "https://mail.google.com/"; category = "Email"; icon = "gmail"; };
  google-calendar = { name = "Google Calendar"; url = "https://calendar.google.com/"; category = "Calendar"; icon = "google-agenda"; };
  google-docs = { name = "Google Docs"; url = "https://docs.google.com/document/"; category = "Office"; icon = "google-docs"; };
  google-drive = { name = "Google Drive"; url = "https://drive.google.com/"; category = "Network"; icon = "google-drive"; };
  google-find-hub = { name = "Find Hub"; url = "https://www.google.com/android/find/"; category = "Utility"; colour = "#1a73e8"; };
  google-home = { name = "Google Home"; url = "https://home.google.com/"; category = "Utility"; colour = "#4285f4"; };
  google-keep = { name = "Google Keep"; url = "https://keep.google.com/"; category = "Office"; icon = "google-keep"; };
  google-maps = { name = "Google Maps"; url = "https://www.google.com/maps"; category = "Maps"; icon = "google-maps"; };
  google-meet = { name = "Google Meet"; url = "https://meet.google.com/"; category = "VideoConference"; icon = "google-meet"; };
  google-messages = { name = "Google Messages"; url = "https://messages.google.com/web/"; category = "InstantMessaging"; colour = "#1a73e8"; };
  google-news = { name = "Google News"; url = "https://news.google.com/"; category = "News"; colour = "#4285f4"; wide = true; };
  google-passwords = { name = "Google Passwords"; url = "https://passwords.google.com/"; category = "Utility"; colour = "#1e8e3e"; };
  google-photos = { name = "Google Photos"; url = "https://photos.google.com/"; category = "Graphics"; icon = "google-photos"; };
  google-sheets = { name = "Google Sheets"; url = "https://docs.google.com/spreadsheets/"; category = "Office"; colour = "#188038"; };
  google-translate = { name = "Google Translate"; url = "https://translate.google.com/"; category = "Utility"; icon = "google-translate"; };
  hbo-max = { name = "HBO Max"; url = "https://play.hbomax.com/"; category = "Video"; colour = "#1b1b1b"; };
  instagram = { name = "Instagram"; url = "https://www.instagram.com/"; category = "Network"; icon = "instagram"; };
  kindle = { name = "Kindle"; url = "https://read.amazon.com.au/"; category = "Literature"; colour = "#1a98d5"; };
  linkedin = { name = "LinkedIn"; url = "https://www.linkedin.com/"; category = "Network"; colour = "#0a66c2"; };
  mygov = { name = "myGov"; url = "https://my.gov.au/"; category = "Office"; colour = "#1c7f94"; };
  netflix = { name = "Netflix"; url = "https://www.netflix.com/"; category = "Video"; icon = "netflix"; };
  onshape = { name = "Onshape"; url = "https://cad.onshape.com/"; category = "Engineering"; colour = "#3c8c2f"; };
  outlook = { name = "Outlook"; url = "https://outlook.office.com/mail/"; category = "Email"; icon = "ms-outlook"; };
  paramount = { name = "Paramount+"; url = "https://www.paramountplus.com/au/"; category = "Video"; colour = "#0064ff"; };
  powerpoint = { name = "PowerPoint"; url = "https://powerpoint.cloud.microsoft/"; category = "Presentation"; icon = "ms-powerpoint"; };
  proton-mail = { name = "Proton Mail"; url = "https://mail.proton.me/"; category = "Email"; icon = "proton-mail"; };
  proton-pass = { name = "Proton Pass"; url = "https://pass.proton.me/"; category = "Utility"; icon = "proton-pass"; };
  reddit = { name = "Reddit"; url = "https://www.reddit.com/"; category = "Network"; icon = "reddit"; };
  slack = { name = "Slack"; url = "https://app.slack.com/client"; category = "InstantMessaging"; icon = "slack"; };
  spotify = { name = "Spotify"; url = "https://open.spotify.com/"; category = "Audio"; icon = "spotify"; };
  steam = { name = "Steam"; url = "https://store.steampowered.com/"; category = "Game"; icon = "steam"; };
  steam-chat = { name = "Steam Chat"; url = "https://steamcommunity.com/chat/"; category = "InstantMessaging"; icon = "steam"; };
  stremio = { name = "Stremio"; url = "https://web.stremio.com/"; category = "Video"; icon = "stremio"; };
  telegram = { name = "Telegram"; url = "https://web.telegram.org/k/"; category = "InstantMessaging"; icon = "telegram"; };
  tiktok = { name = "TikTok"; url = "https://www.tiktok.com/"; category = "Video"; icon = "tiktok"; };
  uber = { name = "Uber"; url = "https://m.uber.com/"; category = "Maps"; colour = "#0f0f0f"; };
  youtube = { name = "YouTube"; url = "https://m.youtube.com/"; category = "Video"; icon = "youtube"; };
  youtube-music = { name = "YouTube Music"; url = "https://music.youtube.com/"; category = "Audio"; icon = "youtube-music"; };
}
