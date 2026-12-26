"""Email notices (Sprint 3 T7): which events send email, the events themselves, and their relay handlers.

Email goes only where someone must act or a money step is final (Nielsen Norman Group, transactional
notifications): approval requests (to who can approve), approval decisions (to who asked), and IPC
certified (to the contract team). Invitation email waits for a decision on how its one-time link is made
(the invitation token is stored only hashed). Everything else stays in the app; Supabase sends the sign-in
and MFA emails itself.
"""
