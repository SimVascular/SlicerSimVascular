/*==============================================================================

  Copyright (c) The Intervention Centre
  Oslo University Hospital, Oslo, Norway. All Rights Reserved.

  See COPYRIGHT.txt
  or http://www.slicer.org/copyright/copyright.txt for details.

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

  This file was originally developed by Rafael Palomar (The Intervention Centre,
  Oslo University Hospital) and was supported by The Research Council of Norway
  through the ALive project (grant nr. 311393).

==============================================================================*/

#include "qSlicerEllipseModule.h"

// Qt includes
#include <QDebug>

// Ellipse Logic includes
#include "vtkSlicerEllipseLogic.h"

// Ellipse Widgets includes
#include "qMRMLMarkupsEllipseWidget.h"

// Markups Widgets includes
#include "qMRMLMarkupsOptionsWidgetsFactory.h"

#include <qSlicerModuleManager.h>
#include <qSlicerApplication.h>

//-----------------------------------------------------------------------------
class qSlicerEllipseModulePrivate
{
public:
  qSlicerEllipseModulePrivate();
};

//-----------------------------------------------------------------------------
// qSlicerEllipseModulePrivate methods

//-----------------------------------------------------------------------------
qSlicerEllipseModulePrivate::qSlicerEllipseModulePrivate() {}

//-----------------------------------------------------------------------------
// qSlicerEllipseModule methods

//-----------------------------------------------------------------------------
qSlicerEllipseModule::qSlicerEllipseModule(QObject* _parent)
  : Superclass(_parent)
  , d_ptr(new qSlicerEllipseModulePrivate)
{
}

//-----------------------------------------------------------------------------
qSlicerEllipseModule::~qSlicerEllipseModule() {}

//-----------------------------------------------------------------------------
bool qSlicerEllipseModule::isHidden() const
{
  // The module has no GUI.
  // Widget options will be shown in Markups module.
  return true;
}

//-----------------------------------------------------------------------------
QString qSlicerEllipseModule::helpText() const
{
  return "This module registers the Ellipse markup type used by SimVascular for elliptical contour placement.";
}

//-----------------------------------------------------------------------------
QString qSlicerEllipseModule::acknowledgementText() const
{
  return "This work has been partially funded by The Research Council of Norway (grant nr. 311393)";
}

//-----------------------------------------------------------------------------
QStringList qSlicerEllipseModule::contributors() const
{
  QStringList moduleContributors;
  moduleContributors << QString("Rafael Palomar (Oslo University Hospital / NTNU)");
  return moduleContributors;
}

//-----------------------------------------------------------------------------
QIcon qSlicerEllipseModule::icon() const
{
  return QIcon(":/Icons/Ellipse.png");
}

//-----------------------------------------------------------------------------
QStringList qSlicerEllipseModule::categories() const
{
  return QStringList() << "SimVascular";
}

//-----------------------------------------------------------------------------
QStringList qSlicerEllipseModule::dependencies() const
{
  return QStringList() << "Markups";
}

//-----------------------------------------------------------------------------
void qSlicerEllipseModule::setup()
{
  this->Superclass::setup();

  // Create and configure the options widgets
  auto optionsWidgetFactory = qMRMLMarkupsOptionsWidgetsFactory::instance();
  optionsWidgetFactory->registerOptionsWidget(new qMRMLMarkupsEllipseWidget());
}

//-----------------------------------------------------------------------------
qSlicerAbstractModuleRepresentation* qSlicerEllipseModule::createWidgetRepresentation()
{
  return nullptr;
}

//-----------------------------------------------------------------------------
vtkMRMLAbstractLogic* qSlicerEllipseModule::createLogic()
{
  return vtkSlicerEllipseLogic::New();
}
