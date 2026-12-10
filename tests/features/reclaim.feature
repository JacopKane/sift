Feature: Reclaiming space, reversibly

  Nothing is deleted. Reclaiming moves paths into a quarantine directory beside a
  manifest recording where each came from, and `undo` puts them back. Emptying
  quarantine is a separate act the person performs, with the whole plan in front
  of them and no agent involved.

  A tool that decides what to delete from a model's judgement has to be
  reversible, because the judgement is sometimes wrong — that is the whole reason
  the verdicts exist.

  Background:
    Given a machine that looks like a developer's Mac
    And the machine has been surveyed

  Scenario: Approving an item moves it out of the way rather than deleting it
    When I reclaim "Sites/client-app/node_modules"
    Then "Sites/client-app/node_modules" is gone from where it was
    And it is sitting in quarantine
    And nothing was deleted

  Scenario: Undo puts everything back exactly where it came from
    When I reclaim "Sites/client-app/node_modules"
    And I undo
    Then "Sites/client-app/node_modules" is back where it was
    And it still holds everything it held before
    And quarantine is empty

  Scenario: Reclaiming reports what it actually freed
    When I reclaim "Sites/client-app/node_modules"
    Then it reports freeing the size of "Sites/client-app/node_modules"

  Scenario: What a proposal excludes is left exactly where it is
    Given a project "app" with a big "logs" folder and "config/local/keep.txt"
    And in "app" a link to "keep.txt", and a link into a folder that nobody may read
    And the row "the rest of app", which leaves "config/local/keep.txt" alone
    And after that survey a folder "new-idea" appears in "app"
    When I put that row in the basket and empty it
    Then "keep.txt", the two folders above it and "new-idea" never moved
    And both links are in the Trash as links
    And everything else the survey saw is in the Trash, each thing with its own line in the record
    When a link to nowhere appears where "logs" was, and I undo
    Then that link is untouched, "logs" is still in the Trash with its line, and the answer says why
    And everything else is back, and both links point where they did

  Scenario: A folder that became a link after the survey is not followed
    Given a project "app" with a "config" folder, and the row "the rest of app"
    And after that survey "config" is replaced by a link to a folder elsewhere
    When I put that row in the basket and empty it
    Then nothing behind that link moved

  Scenario: What became a link after the survey does not go as "the rest of app"
    Given a project "app" with a "config" folder, and the row "the rest of app"
    And after that survey "README.md" and "src" are replaced by links, and a new link "latest" appears
    When I put that row in the basket and empty it
    Then "README.md" and "src" stay as links, and the receipt says that they are not what the survey saw
    And "latest" is in the Trash as a link, with everything else of that row

  Scenario Outline: A thing that is taken whole stays when it has become something else
    Given a <kind> "backup" in Sites, with a row of its own
    And its row is in the basket, and after that "backup" has become <something else>
    When I empty the basket
    Then "backup" never moved, and the receipt says that it is no longer what the survey saw
    And the same happens when I take it as the button on an Ask answer does
    When "backup" is a <kind> again, with new contents, and I take its row
    Then "backup" is in the Trash with its new contents

    Examples:
      | kind   | something else               |
      | file   | a folder of photos           |
      | file   | a link to another file       |
      | file   | a pipe                       |
      | folder | a file                       |
      | folder | a link to a folder elsewhere |

  Scenario: A pipe that I pick by itself moves like anything else
    Given Downloads with the pipes "player.pipe" and "old.pipe"
    And I survey Downloads, and after that "old.pipe" has become a file
    When I take both, as the button on an Ask answer does, and empty the basket
    Then "player.pipe" is in the Trash as the same pipe
    And "old.pipe" never moved, and the receipt says that it is no longer what the survey saw
    When I undo
    Then "player.pipe" is back, and still the same pipe

  Scenario: A link that I survey is followed, and a pipe in it is called what it is
    Given a link "My downloads" to Downloads, with a pipe among the loose files there
    And I survey "My downloads", and its loose files and its folder "trip" are judged to rebuild themselves
    When I put both rows in the basket and empty it
    Then "trip" and every loose file are in the Trash, and the link is where it was
    And only the pipe stayed, and the receipt says that it is not an ordinary file
    When I undo
    Then everything is back where it was, with no new folder beside it

  Scenario Outline: A surveyed folder that leads somewhere else by now is not followed
    Given a link "My downloads" to Downloads, with a pipe among the loose files there
    And a link "Old Mac" to the folder that holds Downloads
    And I survey "<surveyed>", and its loose files and its folder "trip" are judged to rebuild themselves
    And after that "<replaced>" is replaced by <something else> with the same names in it
    When I put both rows in the basket and empty it
    Then nothing in there moved, and the receipt says that it is no longer what the survey saw

    Examples:
      | surveyed          | replaced     | something else           |
      | Downloads         | Downloads    | a link to another folder |
      | My downloads      | My downloads | a link to another folder |
      | My downloads      | My downloads | a real folder            |
      | Old Mac/Downloads | Old Mac      | a link to another folder |
      | Old Mac/Downloads | Old Mac      | a real folder            |

  Scenario: A surveyed folder that has become a file does not go
    Given I survey Downloads itself and put the whole of it in the basket, which no button does
    And after that it is replaced by a file
    When I empty the basket
    Then that file never moved, and the receipt says that it is no longer what the survey saw

  Scenario: The reason why a whole row stayed is said once, and not for each file
    Given I survey Downloads itself, and "loose files in Downloads" is judged to rebuild itself
    And another sift is busy with the record
    When I empty that row, and while sift waits a link takes the place of Downloads
    Then nothing moved, and the receipt says once that Downloads is no longer what the survey saw

  Scenario: Taking loose files takes only the files the survey saw
    Given Downloads holds "dataset-export.zip", "invoice-2023.pdf" and a project "old-site" with its own "node_modules"
    And I survey Downloads itself, and "loose files in Downloads" is judged to rebuild itself
    And after that a link and a folder "new-idea" appear in Downloads
    When I put the rows "loose files in Downloads" and "node_modules" in the basket
    Then the basket shows the size of those files and of node_modules, not of all of Downloads
    When I empty the basket
    Then every loose file is in the Trash, and so is "node_modules", each with its own line in the record
    And the rest of "old-site", the link and "new-idea" never moved
    And both rows are gone, and the list, the map and the totals shrank by what moved
    When I undo
    Then everything is back where it was, with no new folder beside it

  Scenario: Something irreplaceable is moved aside like anything else, and recorded as what it is
    When I reclaim ".ssh"
    Then ".ssh" is gone from where it was
    And the manifest records ".ssh" as irreplaceable
    When I undo
    Then ".ssh" is back where it was

  Scenario: Reclaiming uses the bin this machine already has
    When sift picks where reclaimed things go
    Then it is a bin the desktop already empties, not one we invented

  Scenario: Emptying that bin outside sift does not break undo
    When I reclaim "Sites/client-app/node_modules"
    And the bin is emptied by something other than sift
    And I undo
    Then it says what it could not bring back
    And "Sites/client-app/node_modules" is gone from where it was

  Scenario: Two reclaims are both remembered
    When I reclaim "Sites/client-app/node_modules"
    And I reclaim "Library/Caches"
    Then quarantine holds 2 items

  Scenario: Undo brings back everything, not just the last one
    When I reclaim "Sites/client-app/node_modules"
    And I reclaim "Library/Caches"
    And I undo
    Then "Sites/client-app/node_modules" is back where it was
    And "Library/Caches" is back where it was
    And quarantine is empty

  Scenario Outline: What cannot move whole stays whole, and the receipt says why
    Given <what is in the way>
    When I put "<what I take>" in the basket
    And I empty the basket
    Then every file that was in "<what I take>" is still there, with the same contents
    And no copy of it is in the Trash
    And the record has no line for it
    And the receipt says in words that it <reason>

    Examples:
      | what I take              | what is in the way                                           | reason                                  |
      | Downloads                | macOS lets nobody move or delete the Downloads folder itself | is protected by macOS                   |
      | Sites/client-app/mockups | nobody may change the folder Sites/client-app                | sits in a folder that cannot be changed |
      | USB stick/old photos     | the stick is another disk, and one photo on it is locked     | is on another disk                      |
      | .Trash                   | the Trash itself is in the survey                            | cannot be moved into itself             |
      | Library/Caches           | sift cannot write its record                                 | could not be written down               |
      | Library/Caches           | the disk that holds the record is full                       | could not be written down               |
      | Library/Caches           | nobody may look into the Trash                               | has no safe place in the Trash          |
      | .sift                    | it holds sift's own record                                   | holds sift's own record                 |
      | .sift/manifest.json      | it is sift's own record                                      | holds sift's own record                 |

  Scenario: Stopping sift hard in the middle of an emptying loses nothing
    Given Downloads with 5,000 loose files, and their row in the basket
    When I empty it, and sift is killed as soon as the first files are in the Trash
    Then more than 0 and fewer than 5,000 files have moved
    And every file is in its old place, or in the Trash with its line
    When I start sift again and undo
    Then all 5,000 files are back

  Scenario Outline: Two running sifts wait for each other
    Given a sift that is emptying 5,000 loose files, and the first ones are in the Trash
    When <someone else> <does this>
    Then that waits until the emptying is done
    And every file is in its old place, or in the Trash with its line
    And at the end <what I find>

    Examples:
      | someone else                 | does this            | what I find                                         |
      | a second sift                | empties node_modules | both emptyings in the record, and Undo returns both |
      | a second sift                | undoes               | all 5,000 files back, and no line left              |
      | another tab of the same sift | undoes               | all 5,000 files back, and no line left              |

  Scenario: A basket that two tabs empty at the same time is emptied once
    Given a sift that is emptying 5,000 loose files, and the first ones are in the Trash
    When another tab of the same sift puts node_modules in the basket, and empties it too
    Then that waits until the emptying is done
    And what the second emptying moved is node_modules, and nothing else was tried twice
    And every file is in its old place, or in the Trash with its line

  Scenario Outline: Two sifts that both had to wait do not erase each other
    Given another sift is busy with the record
    When a sift empties "Library/Caches", another one <does this>, and both have to wait
    Then both things are in their old place, or in the Trash with their line

    Examples:
      | does this            |
      | empties node_modules |
      | undoes               |

  Scenario: Deleting the files beside the record lets no second sift in
    Given a sift that is emptying "Library/Caches", and is still reading the record of an older sift
    When every file beside the record is deleted, and a second sift starts to empty node_modules
    Then the second one waits until the first one is done
    And both things are in the Trash, each with its line

  Scenario Outline: A record whose folder is replaced meanwhile loses no line, and neither does the new one
    Given a sift that is <busy with> 800 loose files and one that cannot move, and the first ones are <there>
    When the folder of its record gets another name, and a second sift empties node_modules with a new one
    Then each record names exactly what that sift has in the Trash
    And of the loose files, <what became of the others>
    When I undo with the new record, then put the first one back and undo with that
    Then node_modules and all the loose files are back where they were

    Examples:
      | busy with | there        | what became of the others       |
      | emptying  | in the Trash | those that had not moved stayed |
      | undoing   | back         | every one is back               |

  Scenario Outline: A sift that waited for a folder that is no longer the one of the record does nothing
    Given "Library/Caches" is in the Trash, and another sift is busy with the record
    When a sift <does this> and has to wait, and a folder with a newer record takes the place of the first
    Then it says that it cannot use the record, nothing moved, and both records are as they were

    Examples:
      | does this            |
      | empties node_modules |
      | undoes               |

  Scenario: An undo whose record gets another folder while it reads does nothing
    Given "Library/Caches" is in the Trash, and an undo is still reading the record of an older sift
    When a folder with a newer record takes the place of the first, and the undo reads on
    Then it says that it cannot use the record, nothing moved, and both records are as they were

  Scenario: The record of an older sift still works, also while that sift runs
    Given an older sift moved client-app's "node_modules" to the Trash
    And this sift then moved "Library/Caches"
    And the older sift, still running, then moved old-project's "target"
    When I undo in this sift
    Then each of the three is back where it was, or the answer says why not
    And the older sift's own record file is exactly as the older sift left it

  Scenario: When an older record names one place in the Trash twice, the newest line counts
    Given an older sift moved client-app's "node_modules" to the Trash
    And the Trash was emptied, and the older sift put another-app's "node_modules" in the same place
    And npm install made a new "node_modules" in another-app
    When I undo in this sift
    Then nothing of another-app's is in client-app, and its old "node_modules" is still in the Trash

  Scenario: A project goes back before what was taken out of it, also from an older record
    Given an older sift moved another "client-app" to the Trash, and then the Trash was emptied
    And the older sift moved "Sites/client-app/node_modules", and then "Sites/client-app" to the same place
    When I undo in this sift
    Then client-app is back where it was, with its node_modules in it

  Scenario: A broken record of an older sift is left as it is, and sift says so
    Given an older sift left a record file that is broken
    When I reclaim "Sites/client-app/node_modules"
    Then "Sites/client-app/node_modules" is gone from where it was
    And the receipt says that nothing was taken over from the older record
    When I undo
    Then "Sites/client-app/node_modules" is back where it was
    And the answer to that says it too
    And the older sift's own record file is exactly as the older sift left it

  Scenario Outline: A name that an older record needs is not free while that cannot be read
    Given an older sift moved the node_modules of client-app, and then the Trash was emptied in Finder
    And the older record is half written <until when>
    When I empty the node_modules of another-app
    Then it gets a new name in the Trash, one that an older sift never gives
    And the receipt <says that the older record could not be read>
    When the older record is whole again, and the older sift undoes what is in it
    Then the second is in the Trash with its line, and nothing is in the place of the first

    Examples:
      | until when                | says that the older record could not be read |
      | for a moment              | says nothing about the older record          |
      | for as long as sift looks | says that the older record could not be read |

  Scenario: A clock that was set back does not change the order in which things go back
    Given I emptied "Sites/client-app/node_modules"
    And after that the clock was set back a day, and I emptied all of "client-app"
    And an older sift moved "Library/Caches" to the Trash
    When I undo
    Then the old "client-app" is back with its "node_modules" in it

  Scenario: When sift's own record is broken, nothing moves and nothing is written
    Given I reclaimed "Sites/old-project/target", and after that sift's record was damaged
    When I reclaim "Library/Caches"
    And I undo
    Then "Library/Caches" is back where it was
    And "Sites/old-project/target" is gone from where it was
    And both answers say that the record could not be read, and it is as the damage left it

  Scenario Outline: A name in the Trash is never used twice while the record still needs it
    Given I emptied <the first>, and then the Trash was emptied in Finder
    When I empty <the second>
    Then it gets a new name in the Trash
    When I undo
    Then the second is back in its own place, and nothing is in the place of the first
    And the answer says once that the first is gone

    Examples:
      | the first                                      | the second                                     |
      | the node_modules of client-app                 | the node_modules of another-app                |
      | the loose files of shop/app, notes.txt with it | the loose files of blog/app, notes.txt with it |
      | the folder Assets of the blog                  | the folder assets of the shop                  |

  Scenario Outline: Undo never overwrites, never nests and never forgets
    Given I emptied "Library/Caches", and after that "Sites/client-app/node_modules"
    And since then <what happened>
    When I undo
    Then the old node_modules is <where>, and its line is <line>
    And no file or link that was made there since then is lost
    And an empty folder that did not make room is as it was made
    And the answer says <what I read>
    And "Library/Caches" is <caches>

    Examples:
      | what happened                                     | where              | line | what I read                                     | caches             |
      | nothing                                           | back               | gone | that it is back                                 | back               |
      | an empty node_modules folder was made             | back               | gone | that it is back                                 | back               |
      | npm install made a new node_modules               | still in the Trash | kept | that something is in its place                  | back               |
      | a file called node_modules was made               | still in the Trash | kept | that something is in its place                  | back               |
      | a link to nowhere called node_modules was made    | still in the Trash | kept | that something is in its place                  | back               |
      | a file called client-app took its folder's place  | still in the Trash | kept | that it could not be moved back                 | back               |
      | nobody may look into client-app                   | still in the Trash | kept | that sift cannot tell what is in its place      | back               |
      | nobody may change client-app                      | still in the Trash | kept | that it could not be moved back                 | back               |
      | an empty one was made, and the old one was locked | still in the Trash | kept | that it could not be moved back                 | back               |
      | nobody may look into the Trash                    | still in the Trash | kept | that sift cannot look into the Trash            | still in the Trash |
      | node_modules was deleted from the Trash in Finder | gone               | gone | once, that it is no longer in the Trash         | back               |
      | the same, and npm install made a new one          | gone               | gone | once, that it is gone and a new one is in place | back               |

  Scenario: A thing whose name is too long for the Trash stays, and still goes with its row
    Given a file in Downloads whose name is as long as this disk allows
    When I take that file by itself
    Then it never moved, and the receipt says that it has no safe place in the Trash
    When I take it as one of the loose files in Downloads, and undo
    Then it was in the Trash under its whole name, and it is back

  Scenario Outline: Undo does not follow a folder that leads somewhere else by now
    Given <a sift> moved "<a thing>" to the Trash
    And after that "<a folder above it>" was put aside, with a link to another folder in its place
    When I undo
    Then nothing is in that other folder
    And the thing is still in the Trash with its line, and the answer says why
    When the link is gone, "<a folder above it>" is back in its place, and I undo
    Then the thing is back where it was

    Examples:
      | a sift        | a thing                       | a folder above it |
      | this sift     | Sites/client-app/node_modules | Sites/client-app  |
      | this sift     | Sites/client-app/node_modules | Sites             |
      | this sift     | shortcut-to-app/node_modules  | shortcut-to-app   |
      | an older sift | Sites/client-app/node_modules | Sites/client-app  |

  Scenario Outline: A place in the Trash that an older sift used again is not mixed up
    Given a sift from before the names in the Trash began at 10000 emptied <the first>, and then the Trash was emptied in Finder
    And an older sift moved <the second> to the same place, and a new one was made where that was
    When I undo
    Then the second is still in the Trash, as it was moved, and nothing is in the place of the first
    And the answer says that something else is where the first was in the Trash
    When the new one is put aside, and I undo
    Then the second is back in its own place, and nothing is in the place of the first
    And the answer says once that the first is gone

    Examples:
      | the first                                      | the second                               |
      | the node_modules of client-app                 | the node_modules of another-app          |
      | the loose files of shop/app, notes.txt with it | the whole of blog/app, notes.txt with it |

  Scenario: A place in the Trash that an older sift used twice is not mixed up
    Given an older sift moved the node_modules of client-app, and then the Trash was emptied in Finder
    And I emptied "Library/Caches"
    And an older sift moved the node_modules of another-app to the same place, and a new one was made where that was
    When I undo
    Then the second is still in the Trash, as it was moved, and nothing is in the place of the first
    And the answer says that something else is where the first was in the Trash
    When the new one is put aside, and I undo
    Then the second is back in its own place, and nothing is in the place of the first
    And the answer says once that the first is gone

  Scenario: An older sift that still runs cannot take what this sift moved
    Given I emptied "Library/Caches"
    And an older sift moved the node_modules of client-app, and then the Trash was emptied in Finder
    When I empty the node_modules of another-app
    Then it gets a new name in the Trash, one that an older sift never gives
    When the older sift undoes what is in its own record
    Then the second is in the Trash with its line, and nothing is in the place of the first

  Scenario Outline: An older sift that empties at the same moment never replaces or mixes up what this sift moved
    Given a <kind> "<name>" in client-app for this sift, and one of the same name in another-app for an older sift
    When the older sift empties its own, and this sift empties its own just after the older one picked a name in the Trash
    Then each is in the Trash where exactly one record names it, with what it held before
    And no place in the Trash is named by both records
    When each sift undoes what is in its own record
    Then both are back in their own places, each with its own contents

    Examples:
      | kind   | name         |
      | file   | notes.txt    |
      | folder | node_modules |

  Scenario: What somebody else put in the place of a thing in the Trash stays there
    Given I emptied the node_modules of client-app, and then the Trash was emptied in Finder
    And somebody put another node_modules in the same place in the Trash
    When I undo
    Then that other one is still in the Trash, and nothing is in the place of the first
    And the answer says that something else is where the first was in the Trash
    When that other one is gone from the Trash, and I undo
    Then the answer says once that the first is gone

  Scenario: A thing that did not move is never called gone, also when the record could not say so
    Given the record is on a small disk, with room for one more record of 400 files, and not for two
    And a row of 400 files, one of them locked
    When I empty that row, and with it "client-app" and the "node_modules" in it
    Then the record still names the locked file, because it could not be written again
    When I undo
    Then everything is in its own place, and the answer says what never left by itself
    And quarantine is empty

  Scenario: When the record cannot be written after an undo, nothing is lost
    Given the record is on a small disk, and I emptied "Library/Caches"
    And after that the disk is full
    When I undo
    Then "Library/Caches" is back where it was
    When there is room again, I empty "Library/Caches" again, and a new one is made in its place
    And I undo
    Then the answer says only that "Library/Caches" stayed in the Trash, because something is in its place
    And it is still in the Trash with its line, and so is its place

  Scenario: Sift's own record cannot be taken while another sift replaces it
    Given a folder with 5,000 files, and sift's own record in the survey
    When I take both, while another sift empties one thing after the other
    Then the record never moved, and the receipt says that it holds sift's own record
    And the folder and all the other things are in the Trash, each with its line

  Scenario Outline: What was taken out of a folder waits while that folder is in the Trash
    Given I emptied "<node_modules>"<and then>
    And after that I emptied all of "client-app"
    And somebody made a new "client-app" in its place
    When I undo
    Then the new one is as it was made, and all that was taken is in the Trash with its line
    And the answer says that "node_modules" waits for "client-app"
    When the new one is put aside, and I undo
    Then the old "client-app" is back with its "node_modules" in it

    Examples:
      | node_modules                  | and then                 |
      | Sites/client-app/node_modules |                          |
      | shortcut-to-app/node_modules  |                          |
      | Sites/client-app/node_modules | , and Finder put it back |
      | Sites/Client-App/node_modules |                          |

  Scenario: A file does not go where an empty folder is by now
    Given this sift moved "Documents/contract-signed.pdf" to the Trash
    And after that a folder with a Finder tag was made in its place, with nothing in it
    When I undo
    Then that folder is as it was made
    And the thing is still in the Trash with its line, because something is in its place
    When that folder is put aside, and I undo
    Then the thing is back where it was

  Scenario: A file does not go where another file is by now
    Given this sift moved "Documents/contract-signed.pdf" to the Trash
    And after that another file with words of its own was saved in its place
    When I undo
    Then that file still has its own words
    And the thing is still in the Trash with its line, because something is in its place
    When that file is put aside, and I undo
    Then the thing is back where it was

  Scenario: Undo never replaces a file that an app saves at that very moment
    Given 6 loose files in Downloads, and I emptied them
    And an app that saves a new file in the place of every second one, each time just as Undo moves it back
    When I undo while that app runs
    Then every file that the app saved is still there, with what the app wrote
    And where the app was first, the old file is still in the Trash with its line, and the answer says that something is in its place
    And every other file is back where it was
    When the app's files are put aside, and I undo
    Then all 6 files are back where they were, and quarantine is empty

  Scenario: Empty never replaces what somebody puts in the Trash at that very moment
    Given 6 loose files in Downloads, each picked by itself
    And somebody who puts a file of his own in the Trash under the name sift is about to use for every second one, each time just as sift moves it
    When I empty them while he does that
    Then everything he put in the Trash is still there, with what he wrote
    And where he was first, my file never moved, has no line, and the receipt says that it has no safe place in the Trash
    And every other file of mine is in the Trash with its line
    When I undo
    Then every file of mine is in its old place, and everything he put in the Trash is still there

  Scenario: Undo on the home disk moves in one step and leaves no gap after a look
    Given this sift moved "Documents/contract-signed.pdf" to the Trash
    And an app that saves a file in its place just after a look finds the place free and before a plain rename
    When I undo while that app waits for the plain rename
    Then whatever the app saved is still there, with what the app wrote
    And sift never took the look and the plain rename, and the thing is back where it was

  Scenario: A private folder that undo has to make again is private again
    Given a private folder "Documents/letters", and I emptied "drafts" out of it
    And after that the private folder was deleted
    When I undo
    Then "drafts" is back, and still nobody else may look into "letters"

  Scenario: A line goes only when its own thing has left the Trash
    Given I emptied a file that has a second name, and the second name was put in its old place
    And I emptied that too, so one file is in the Trash twice
    When I undo
    Then one of them is in the old place
    And the other is still in the Trash with its line, because something is in its place

  Scenario: A Trash on a disk that is not there has not been emptied
    Given I emptied a photo on a USB stick that has a Trash of its own
    When the stick is out, and I undo
    Then the photo still has its line, and the answer says that sift cannot look into the Trash
    When the stick is in again, and I undo
    Then the photo is back on the stick

  Scenario: An empty file that gets another number when it moves comes back too
    Given a USB stick with an empty file, and a Trash of its own on it
    When I take that file from the stick, and undo
    Then it is back, and quarantine is empty

  Scenario: A folder that stayed is counted, also when one whose name differs only in capitals moved
    Given a USB stick that tells capitals apart, with a folder "App" and a locked folder "app"
    When I empty both
    Then the answer says that 1 thing moved and 1 stayed, and gives a reason for "app"
