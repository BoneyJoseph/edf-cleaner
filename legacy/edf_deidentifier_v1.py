import os
import tkinter as tk
from tkinter import filedialog, messagebox
from tkcalendar import Calendar
from datetime import datetime


def edf_deidentify(file_path, patient_info_text, date_text):
    """
    Deidentifies the content of a given EDF file by overwriting specific fields.
    """
    if not os.path.isfile(file_path):
        raise FileNotFoundError(f"Invalid file: {file_path}")

    recording_info_text = ""  # You can change this to a different default if needed

    # Try to open file with a known encoding
    try:
        with open(file_path, "r+", encoding="utf-8") as f:
            f.write('%-8s' % "0")
            f.write('%-80s' % patient_info_text)  # Remove patient info
            f.write('%-80s' % recording_info_text)  # Remove recording info
            f.write(date_text)  # Write the selected date
    except (UnicodeDecodeError, IOError) as e:
        raise Exception(f"Error processing {file_path}: {e}")


def browse_folder():
    """
    Opens a folder dialog to select a folder containing EDF files.
    """
    folder = filedialog.askdirectory()
    if folder:
        entry_folder.delete(0, tk.END)
        entry_folder.insert(0, folder)


def process_files():
    """
    Processes all EDF files in the selected folder by overwriting them with custom text.
    """
    folder_path = entry_folder.get()
    patient_info_text = entry_patient_info.get()
    selected_date = calendar.get_date()

    if not folder_path:
        messagebox.showerror("Error", "No folder selected.")
        return

    if not os.path.isdir(folder_path):
        messagebox.showerror("Error", "Selected path is not a valid directory.")
        return

    # Convert selected date into the format used by the EDF files (DD.MM.YY)
    try:
        date_obj = datetime.strptime(selected_date, '%d.%m.%Y').date()
        date_text = date_obj.strftime('%d.%m.%y')
    except ValueError:
        messagebox.showerror("Error", "Invalid date format.")
        return

    # Find all .edf files in the folder
    edf_files = [f for f in os.listdir(folder_path) if f.lower().endswith('.edf')]

    if not edf_files:
        messagebox.showwarning("Warning", "No EDF files found in the selected folder.")
        return

    files_processed = 0
    errors = []
    for filename in edf_files:
        file_path = os.path.join(folder_path, filename)
        try:
            edf_deidentify(file_path, patient_info_text, date_text)
            files_processed += 1
        except Exception as e:
            errors.append(str(e))

    # Show success and errors
    if files_processed > 0:
        messagebox.showinfo("Success", f"Processed {files_processed} files successfully.")
    if errors:
        messagebox.showwarning("Errors", "\n".join(errors))


# Create the main window
root = tk.Tk()
root.title("© Bioelectronics Neurophysiology and Engineering Lab")

# Configure grid columns and rows
root.columnconfigure(0, weight=1)
root.columnconfigure(1, weight=3)
root.columnconfigure(2, weight=1)
root.rowconfigure(0, weight=1)
root.rowconfigure(1, weight=1)
root.rowconfigure(2, weight=1)
root.rowconfigure(3, weight=1)

# Create and place widgets
tk.Label(root, text="Subject ID:").grid(row=2, column=0, padx=10, pady=5, sticky=tk.W)
entry_patient_info = tk.Entry(root, width=50)
entry_patient_info.grid(row=2, column=1, padx=10, pady=5)
tk.Label(root, text="Can be left blank").grid(row=2, column=2, padx=10, pady=5, sticky=tk.W)

tk.Label(root, text="Folder Path:").grid(row=3, column=0, padx=10, pady=5, sticky=tk.W)
entry_folder = tk.Entry(root, width=50)
entry_folder.grid(row=3, column=1, padx=10, pady=5)

tk.Button(root, text="Browse...", command=browse_folder, width=12).grid(row=3, column=2, padx=10, pady=5, sticky=tk.W)

# Add Calendar widget for date selection
tk.Label(root, text="Recording Date:").grid(row=4, column=0, padx=10, pady=5, sticky=tk.W)
default_date = datetime(2001, 1, 1)  # Set the default date to January 1, 2001
calendar = Calendar(root, year=2001, month=1, day=1, date_pattern='dd.mm.yyyy', selectmode='day', mindate=default_date, maxdate=datetime(2199, 12, 31))
calendar.grid(row=4, column=1, padx=10, pady=5)

# Set the default date on the calendar widget
calendar.selection_set(default_date)

tk.Button(root, text="Deidentify", command=process_files, width=20).grid(row=5, column=0, padx=10, pady=10, columnspan=3)

# Add author info
tk.Label(root, text="Boney Joseph, MD", anchor=tk.CENTER).grid(row=6, column=2, padx=10, pady=5, sticky=tk.W)
tk.Label(root, text="EDF/EDF+ Deidentifier", anchor=tk.E).grid(row=1, column=1, padx=10, pady=5, sticky=tk.N)

# Start the Tkinter event loop
root.mainloop()
