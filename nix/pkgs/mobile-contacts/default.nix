# GNOME Contacts whose editor and selection mode answer the phone's back swipe, which reaches apps as Alt+Left.
# Without the patch the swipe does nothing there: both hold their page open until Cancel is tapped.
{ gnome-contacts }:

gnome-contacts.overrideAttrs (old: {
  patches = (old.patches or [ ]) ++ [ ./back.patch ];
})
