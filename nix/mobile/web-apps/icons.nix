# The services' own icons that Papirus lacks. docs/nixos/web-apps.md.
#
# They are trademarks of the services, so the build fetches them and this repository holds none. The collections are
# pinned by commit or version; the two on a service's own site and the App Store's Kindle can be moved by their owner,
# and then the build stops until the new address is written here. Kindle's is the picture as it was uploaded: the App
# Store's smaller ones are made on demand, and their bytes differ from one of its servers to the next.
#
#   ink     a one-colour mark is drawn in this colour instead of its own.
#   plate   the mark goes on a rounded square of this colour, as in the service's own app icon.
#   round   the picture is a full square; its corners are rounded.
let
  dashboard = name: "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons@a3b1928ca23eb004d33577c7473474aeb0d58bef/svg/${name}.svg";
  selfhst = name: "https://cdn.jsdelivr.net/gh/selfhst/icons@abcc063708df077f02d1989aa174417932905602/svg/${name}.svg";
in
{
  aliexpress = { url = dashboard "aliexpress"; hash = "sha256-QmdHec3bz0+xfRnNqf4r3VDOOYh2uFeiZ3ditzsOqOo="; };
  canva = { url = "https://cdn.jsdelivr.net/gh/glincker/thesvg@066b478145f23b4ebc4993865dcb5fb3b2920b48/public/icons/canva/default.svg"; hash = "sha256-JCu4LtK+l85CE6MZe77uVYxJ0mhVI3KoW1ubQL9zsEk="; };
  chatgpt = { url = dashboard "openai-light"; hash = "sha256-XJRJjd1h883hiu6U0tGopZMyklO+0kw+hOxBmJBVPwk="; ink = "#ffffff"; };
  claude = { url = dashboard "claude-ai"; hash = "sha256-nmYj6cA0YsUfDPcfJOOL7I5uG5MJI2PmPfWApvCk2+A="; };
  commbank = { url = "https://www.commbank.com.au/content/dam/commbank/commBank-logo.svg"; hash = "sha256-wLoAbyM6Zs8pFUz0BZqgAUphC7EHes/zsFfRde94Img="; };
  doordash = { url = selfhst "doordash"; hash = "sha256-rMVz/ZMqtOOd7HFil6fnPrF/mQqHN86jJTq3rsxTTEk="; };
  gemini = { url = dashboard "google-gemini"; hash = "sha256-zaLfZjHV+iJ94/oE7XjPNU+RC6kqnwhudFVlXBCtnQk="; };
  google-find-hub = { url = dashboard "google-find"; hash = "sha256-2JeltyCF1RSyPm0CGztt6TDE0vGW7hmKr82p1XNaGm8="; };
  google-home = { url = dashboard "google-home"; hash = "sha256-VDv0SUzEdpHmHNvSkp4okYKhi5G8MhvEko8vTUHyGYY="; };
  google-messages = { url = dashboard "google-messages"; hash = "sha256-FmTzYtu7R2WcfbjW9Rr6fp1RqRiVr2LxCpzdEO/0WhU="; };
  google-news = { url = dashboard "google-news"; hash = "sha256-tbHy9a3I0Q/OXebC5hYzVMeRSxovxGmrN5+6/TdK4cI="; };
  google-passwords = { url = dashboard "google-password-manager"; hash = "sha256-CGgUUrvSIIfaV8w/aXk7tXcQGpQ00Hm3XxdbOy5nde4="; };
  google-sheets = { url = dashboard "google-sheets"; hash = "sha256-1bekrHhwG4cGkYK1eA1clm/8t3FRGWGP/CFa5Cm0aJg="; };
  hbo-max = { url = selfhst "hbo-max-light"; hash = "sha256-UscBFiCKjkMfTeFdxXjubFLX/rFuTZQvKtC9QGX/ipE="; };
  kindle = { url = "https://a1.mzstatic.com/us/r1000/0/Purple211/v4/46/1f/48/461f4817-447d-d990-c522-85eae6fc69f7/AppIcon-0-0-1x_U007emarketing-0-7-0-sRGB-0-0-85-220.png"; hash = "sha256-YQaE3Obb5dmlor10sklTcnNCulVocYWxEmg52ICKla8="; round = true; };
  linkedin = { url = dashboard "linkedin"; hash = "sha256-Z/COcU6aigYojx163H6YQMRQwR+K9vsYR0Jfx/GGyhs="; };
  mygov = { url = "https://my.gov.au/content/dam/mygov/public/images/brand/icon-180x180.png"; hash = "sha256-MmuL3oNejsMWx5AqwzHvTReedjjjzUxDrXRX76S7nnA="; ink = "#ffffff"; };
  onshape = { url = dashboard "onshape-dark"; hash = "sha256-d5Albm5Ochs2e+i4aKxGTm+14/hxUjUGOoP8LyyfhFc="; };
  paramount = { url = dashboard "paramount-plus"; hash = "sha256-+Z6inCkilBKNNvP4/gakqW8NU0HecFv6tmnj+BeEsXk="; };
  uber = { url = "https://cdn.jsdelivr.net/npm/simple-icons@16.42.0/icons/uber.svg"; hash = "sha256-jlgCMiNtQ8cVY3YYzjFiHyr8gCoir5sScG3BU8alIAI="; ink = "#ffffff"; plate = "#000000"; };
}
